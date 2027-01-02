"""Configuration management for NSW Fuel Station App."""

from __future__ import annotations

import json
import logging
import os
import secrets
import sqlite3
import sys
import threading
import yaml

from pathlib import Path
from typing import Optional, List, Dict, Any

from dotenv import load_dotenv

_LOGGER = logging.getLogger(__name__)

# --- Constants ---

# Allowed fuel types
ALLOWED_FUEL_TYPES = [
    "E10",
    "U91",
    "E85",
    "P95",
    "P98",
    "DL",
    "PDL",
    "B20",
    "LPG",
    "CNG",
    "EV",
]

# Default configuration values
DEFAULT_POLL_INTERVAL = 60  # minutes
DEFAULT_LOG_LEVEL = "INFO"
DEFAULT_TIMEZONE = "Australia/Sydney"
DEFAULT_MQTT_PORT = 1883
DEFAULT_MQTT_DISCOVERY_PREFIX = "homeassistant"

# Database schema version
SCHEMA_VERSION = 1

# --- Logging ---

def setup_logging(log_level: str):
    """Configure logging for the application."""
    numeric_level = getattr(logging, log_level.upper(), None)
    if not isinstance(numeric_level, int):
        numeric_level = logging.INFO

    logging.basicConfig(
        level=numeric_level,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        handlers=[
            logging.StreamHandler(sys.stdout)
        ]
    )


# --- Database Manager ---

class ConfigDatabase:
    """Manage configuration storage in SQLite database."""

    def __init__(self, db_path: str = "config.db"):
        """Initialize database connection.
        
        Args:
            db_path: Path to the SQLite database file
        """
        self.db_path = db_path
        self._local = threading.local()

    @property
    def conn(self) -> sqlite3.Connection:
        """Get the thread-local database connection, establishing it if necessary."""
        if not hasattr(self._local, 'conn') or self._local.conn is None:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return self._local.conn

    def connect(self) -> bool:
        """Connect to the database and initialize schema if needed.
        
        Uses WAL mode for better concurrent read/write performance across
        Gunicorn worker processes, and a busy timeout to avoid 'database is
        locked' errors during contention.
        
        Returns:
            True if connection successful, False otherwise
        """
        try:
            _ = self.conn
            self._init_schema()
            # Restrict database file permissions to owner-only
            try:
                os.chmod(self.db_path, 0o600)
            except Exception:
                pass
            return True
        except Exception as exc:
            _LOGGER.error("Failed to connect to database: %s", exc)
            return False


    def _init_schema(self):
        """Initialize database schema if it doesn't exist."""
        cursor = self.conn.cursor()
        
        # Create schema version table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Create settings table for InfluxDB and app configuration
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Create stations table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS stations (
                station_id INTEGER PRIMARY KEY,
                au_state TEXT DEFAULT 'NSW',
                fuel_types TEXT NOT NULL,
                discount REAL DEFAULT 0.0,
                station_name TEXT DEFAULT '',
                station_address TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Create price_alerts table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS price_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                station_id INTEGER NOT NULL,
                fuel_type TEXT NOT NULL,
                threshold REAL NOT NULL,
                enabled INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(station_id, fuel_type)
            )
        """)

        # Create users table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                session_token TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Create webauthn_credentials table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS webauthn_credentials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                credential_id BLOB UNIQUE NOT NULL,
                public_key BLOB NOT NULL,
                sign_count INTEGER NOT NULL DEFAULT 0,
                transports TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
            )
        """)
        
        # Create login_attempts table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS login_attempts (
                key TEXT PRIMARY KEY,
                attempts TEXT NOT NULL,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        
        # Add au_state column if it doesn't exist (for migration)
        try:
            cursor.execute("ALTER TABLE stations ADD COLUMN au_state TEXT DEFAULT 'NSW'")
        except sqlite3.OperationalError:
            # Column already exists
            pass
        
        # Add discount column if it doesn't exist (for migration)
        try:
            cursor.execute("ALTER TABLE stations ADD COLUMN discount REAL DEFAULT 0.0")
        except sqlite3.OperationalError:
            # Column already exists
            pass

        # Add station_name and station_address columns if they don't exist (for migration)
        for col in ("station_name", "station_address"):
            try:
                cursor.execute(f"ALTER TABLE stations ADD COLUMN {col} TEXT DEFAULT ''")
            except sqlite3.OperationalError:
                pass

        # Add session_token column to users table if it doesn't exist (for migration)
        try:
            cursor.execute("ALTER TABLE users ADD COLUMN session_token TEXT DEFAULT ''")
        except sqlite3.OperationalError:
            pass

        # Create indexes for foreign keys / frequent lookups
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_webauthn_user_id ON webauthn_credentials(user_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_price_alerts_station_id ON price_alerts(station_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_login_attempts_updated_at ON login_attempts(updated_at)")
        
        # Check if schema exists
        cursor.execute("SELECT version FROM schema_version WHERE version = ?", (SCHEMA_VERSION,))
        if not cursor.fetchone():
            cursor.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
        
        self.conn.commit()
        _LOGGER.info("Database schema initialized")

    def get_setting(self, key: str) -> Optional[str]:
        """Get a setting value by key.
        
        Args:
            key: Setting key
            
        Returns:
            Setting value or None if not found
        """
        if not self.conn:
            return None
        
        cursor = self.conn.cursor()
        cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row['value'] if row else None

    def set_setting(self, key: str, value: str) -> bool:
        """Set a setting value.
        
        Args:
            key: Setting key
            value: Setting value
            
        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            return False
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP
            """, (key, value))
            self.conn.commit()
            return True
        except Exception as exc:
            _LOGGER.error("Failed to set setting %s: %s", key, exc)
            return False

    def set_settings(self, updates: Dict[str, str]) -> bool:
        """Atomically persist multiple settings in a single transaction."""
        if not self.conn:
            return False
        if not updates:
            return True

        try:
            cursor = self.conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.executemany("""
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = CURRENT_TIMESTAMP
            """, list(updates.items()))
            self.conn.commit()
            return True
        except Exception as exc:
            try:
                self.conn.rollback()
            except Exception:
                pass
            _LOGGER.error("Failed to atomically save settings: %s", exc)
            return False

    def get_all_settings(self) -> Dict[str, str]:
        """Get all settings as a dictionary.
        
        Returns:
            Dictionary of all settings
        """
        if not self.conn:
            return {}
        
        cursor = self.conn.cursor()
        cursor.execute("SELECT key, value FROM settings")
        return {row['key']: row['value'] for row in cursor.fetchall()}

    def get_stations(self) -> List[Dict[str, Any]]:
        """Get all configured stations.
        
        Returns:
            List of station dictionaries
        """
        if not self.conn:
            return []
        
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT station_id, au_state, fuel_types, discount, station_name, station_address FROM stations"
        )
        
        stations = []
        for row in cursor.fetchall():
            stations.append({
                'station_id': row['station_id'],
                'au_state': row['au_state'] or 'NSW',
                'fuel_types': json.loads(row['fuel_types']),
                'discount': row['discount'] if row['discount'] is not None else 0.0,
                'station_name': row['station_name'] or '',
                'station_address': row['station_address'] or '',
            })
        return stations

    def add_station(
        self,
        station_id: int,
        fuel_types: List[str],
        au_state: str = 'NSW',
        discount: float = 0.0,
        station_name: str = '',
        station_address: str = '',
    ) -> bool:
        """Add a new station."""
        if not self.conn:
            return False
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO stations (
                    station_id, au_state, fuel_types, discount,
                    station_name, station_address, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            """, (station_id, au_state, json.dumps(fuel_types), discount, station_name, station_address))
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            _LOGGER.error("Station %d already exists", station_id)
            return False
        except Exception as exc:
            _LOGGER.error("Failed to add station %d: %s", station_id, exc)
            return False

    def update_station(
        self,
        station_id: int,
        fuel_types: List[str],
        au_state: str = 'NSW',
        discount: float = 0.0,
        station_name: Optional[str] = None,
        station_address: Optional[str] = None,
    ) -> bool:
        """Update a station's fuel types, state, discount, and optional metadata."""
        if not self.conn:
            return False
        
        try:
            cursor = self.conn.cursor()
            if station_name is not None or station_address is not None:
                cursor.execute("""
                    UPDATE stations
                    SET fuel_types = ?, au_state = ?, discount = ?,
                        station_name = COALESCE(?, station_name),
                        station_address = COALESCE(?, station_address),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE station_id = ?
                """, (json.dumps(fuel_types), au_state, discount, station_name, station_address, station_id))
            else:
                cursor.execute("""
                    UPDATE stations
                    SET fuel_types = ?, au_state = ?, discount = ?, updated_at = CURRENT_TIMESTAMP
                    WHERE station_id = ?
                """, (json.dumps(fuel_types), au_state, discount, station_id))
            self.conn.commit()
            return cursor.rowcount > 0
        except Exception as exc:
            _LOGGER.error("Failed to update station %d: %s", station_id, exc)
            return False

    def update_station_metadata(self, station_id: int, station_name: str, station_address: str = '') -> bool:
        """Update cached station name and address in SQLite."""
        if not self.conn:
            return False
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                UPDATE stations
                SET station_name = ?, station_address = ?, updated_at = CURRENT_TIMESTAMP
                WHERE station_id = ?
            """, (station_name or '', station_address or '', station_id))
            self.conn.commit()
            return cursor.rowcount > 0
        except Exception as exc:
            _LOGGER.error("Failed to update metadata for station %d: %s", station_id, exc)
            return False

    def delete_station(self, station_id: int) -> bool:
        """Delete a station and cascade-delete its price alerts atomically.
        
        Args:
            station_id: Station ID
            
        Returns:
            True if successful, False otherwise
        """
        if not self.conn:
            return False
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("DELETE FROM price_alerts WHERE station_id = ?", (station_id,))
            cursor.execute("DELETE FROM stations WHERE station_id = ?", (station_id,))
            deleted = cursor.rowcount > 0
            self.conn.commit()
            return deleted
        except Exception as exc:
            try:
                self.conn.rollback()
            except Exception:
                pass
            _LOGGER.error("Failed to delete station %d: %s", station_id, exc)
            return False

    def get_alerts(self) -> List[Dict[str, Any]]:
        """Get all configured price alerts."""
        if not self.conn:
            return []
        
        cursor = self.conn.cursor()
        cursor.execute("SELECT id, station_id, fuel_type, threshold, enabled FROM price_alerts")
        
        alerts = []
        for row in cursor.fetchall():
            alerts.append({
                'id': row['id'],
                'station_id': row['station_id'],
                'fuel_type': row['fuel_type'],
                'threshold': row['threshold'],
                'enabled': bool(row['enabled'])
            })
        return alerts

    def add_alert(self, station_id: int, fuel_type: str, threshold: float) -> bool:
        """Add a new price alert."""
        if not self.conn:
            return False
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                INSERT INTO price_alerts (station_id, fuel_type, threshold, updated_at)
                VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(station_id, fuel_type) DO UPDATE SET
                    threshold = excluded.threshold,
                    enabled = 1,
                    updated_at = CURRENT_TIMESTAMP
            """, (station_id, fuel_type, threshold))
            self.conn.commit()
            return True
        except Exception as exc:
            _LOGGER.error("Failed to add alert for %d/%s: %s", station_id, fuel_type, exc)
            return False

    def delete_alert(self, alert_id: int) -> bool:
        """Delete a price alert."""
        if not self.conn:
            return False
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("DELETE FROM price_alerts WHERE id = ?", (alert_id,))
            self.conn.commit()
            return cursor.rowcount > 0
        except Exception as exc:
            _LOGGER.error("Failed to delete alert %d: %s", alert_id, exc)
            return False

    def toggle_alert(self, alert_id: int, enabled: bool) -> bool:
        """Toggle a price alert enabled state."""
        if not self.conn:
            return False
        
        try:
            cursor = self.conn.cursor()
            cursor.execute("""
                UPDATE price_alerts
                SET enabled = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (1 if enabled else 0, alert_id))
            self.conn.commit()
            return cursor.rowcount > 0
        except Exception as exc:
            _LOGGER.error("Failed to toggle alert %d: %s", alert_id, exc)
            return False

    def check_rate_limit(self, key: str, max_attempts: int = 5, window_seconds: int = 60) -> bool:
        """Check and update a rate limit entry atomically in the SQLite database.
        
        Returns:
            True if within limits, False if rate limit exceeded.
        """
        import time
        if not self.conn:
            return True
            
        now = time.time()
        try:
            cursor = self.conn.cursor()
            # Acquire write lock immediately so concurrent workers cannot race past the limit
            cursor.execute("BEGIN IMMEDIATE")
            
            # Periodically prune stale entries older than 1 hour to prevent unbounded growth
            cursor.execute(
                "DELETE FROM login_attempts WHERE updated_at < datetime('now', '-1 hour')"
            )
            
            cursor.execute("SELECT attempts FROM login_attempts WHERE key = ?", (key,))
            row = cursor.fetchone()
            
            attempts = []
            if row:
                try:
                    attempts = json.loads(row['attempts'])
                except Exception:
                    pass
            
            # Filter attempts to only keep those within the window
            attempts = [t for t in attempts if now - t < window_seconds]
            
            if len(attempts) >= max_attempts:
                cursor.execute("""
                    INSERT INTO login_attempts (key, attempts, updated_at)
                    VALUES (?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(key) DO UPDATE SET
                        attempts = excluded.attempts,
                        updated_at = CURRENT_TIMESTAMP
                """, (key, json.dumps(attempts)))
                self.conn.commit()
                return False
                
            attempts.append(now)
            cursor.execute("""
                INSERT INTO login_attempts (key, attempts, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET
                    attempts = excluded.attempts,
                    updated_at = CURRENT_TIMESTAMP
            """, (key, json.dumps(attempts)))
            self.conn.commit()
            return True
        except Exception as exc:
            try:
                self.conn.rollback()
            except Exception:
                pass
            _LOGGER.error("Failed to check rate limit in DB for %s: %s", key, exc)
            return True  # Fail-safe to avoid blocking users on DB failure

    # --- User Management ---

    def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        """Get a user by ID."""
        if not self.conn:
            return None
        cursor = self.conn.cursor()
        cursor.execute("SELECT id, username, password_hash, session_token FROM users WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_user_by_username(self, username: str) -> Optional[Dict[str, Any]]:
        """Get a user by username."""
        if not self.conn:
            return None
        cursor = self.conn.cursor()
        cursor.execute("SELECT id, username, password_hash, session_token FROM users WHERE username = ?", (username,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def create_user(self, username: str, password_hash: str) -> Optional[int]:
        """Create a new user and return the ID."""
        if not self.conn:
            return None
        try:
            cursor = self.conn.cursor()
            session_token = secrets.token_hex(16)
            cursor.execute(
                "INSERT INTO users (username, password_hash, session_token) VALUES (?, ?, ?)",
                (username, password_hash, session_token)
            )
            self.conn.commit()
            return cursor.lastrowid
        except sqlite3.IntegrityError:
            _LOGGER.error("User %s already exists", username)
            return None
        except Exception as exc:
            _LOGGER.error("Failed to create user %s: %s", username, exc)
            return None

    def create_first_user(self, username: str, password_hash: str) -> Optional[int]:
        """Atomically create the initial admin user only if no users exist."""
        if not self.conn:
            return None
        try:
            cursor = self.conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            cursor.execute("SELECT COUNT(*) FROM users")
            if cursor.fetchone()[0] > 0:
                self.conn.rollback()
                return None
            session_token = secrets.token_hex(16)
            cursor.execute(
                "INSERT INTO users (username, password_hash, session_token) VALUES (?, ?, ?)",
                (username, password_hash, session_token)
            )
            self.conn.commit()
            return cursor.lastrowid
        except Exception as exc:
            try:
                self.conn.rollback()
            except Exception:
                pass
            _LOGGER.error("Failed to create first user %s: %s", username, exc)
            return None

    def update_password(self, user_id: int, password_hash: str) -> bool:
        """Update a user's password hash and rotate their session_token to invalidate old sessions."""
        if not self.conn:
            return False
        try:
            cursor = self.conn.cursor()
            new_token = secrets.token_hex(16)
            cursor.execute(
                "UPDATE users SET password_hash = ?, session_token = ? WHERE id = ?",
                (password_hash, new_token, user_id)
            )
            self.conn.commit()
            return cursor.rowcount > 0
        except Exception as exc:
            _LOGGER.error("Failed to update password for user %d: %s", user_id, exc)
            return False

    def get_user_count(self) -> int:
        """Get the total number of users."""
        if not self.conn:
            return 0
        cursor = self.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM users")
        return cursor.fetchone()[0]

    # --- WebAuthn Credential Management ---

    def get_credentials_by_user(self, user_id: int) -> List[Dict[str, Any]]:
        """Get all WebAuthn credentials for a user."""
        if not self.conn:
            return []
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT id, credential_id, public_key, sign_count, transports FROM webauthn_credentials WHERE user_id = ?",
            (user_id,)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_credential_by_id(self, credential_id: bytes) -> Optional[Dict[str, Any]]:
        """Get a WebAuthn credential by its ID."""
        if not self.conn:
            return None
        cursor = self.conn.cursor()
        cursor.execute(
            "SELECT id, user_id, credential_id, public_key, sign_count, transports FROM webauthn_credentials WHERE credential_id = ?",
            (credential_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def add_credential(self, user_id: int, credential_id: bytes, public_key: bytes, sign_count: int, transports: Optional[str] = None) -> bool:
        """Add a new WebAuthn credential for a user."""
        if not self.conn:
            return False
        try:
            cursor = self.conn.cursor()
            cursor.execute(
                "INSERT INTO webauthn_credentials (user_id, credential_id, public_key, sign_count, transports) VALUES (?, ?, ?, ?, ?)",
                (user_id, credential_id, public_key, sign_count, transports)
            )
            self.conn.commit()
            return True
        except Exception as exc:
            _LOGGER.error("Failed to add credential for user %d: %s", user_id, exc)
            return False

    def update_credential_sign_count(self, credential_id: bytes, sign_count: int) -> bool:
        """Update the sign count for a WebAuthn credential."""
        if not self.conn:
            return False
        try:
            cursor = self.conn.cursor()
            cursor.execute(
                "UPDATE webauthn_credentials SET sign_count = ? WHERE credential_id = ?",
                (sign_count, credential_id)
            )
            self.conn.commit()
            return cursor.rowcount > 0
        except Exception as exc:
            _LOGGER.error("Failed to update sign count: %s", exc)
            return False

    def delete_credential(self, credential_id_hex: str, user_id: int) -> bool:
        """Delete a WebAuthn credential."""
        if not self.conn:
            return False
        try:
            # We receive hex from UI usually
            credential_id = bytes.fromhex(credential_id_hex)
            cursor = self.conn.cursor()
            cursor.execute(
                "DELETE FROM webauthn_credentials WHERE credential_id = ? AND user_id = ?",
                (credential_id, user_id)
            )
            self.conn.commit()
            return cursor.rowcount > 0
        except Exception as exc:
            _LOGGER.error("Failed to delete credential: %s", exc)
            return False

    def close(self):
        """Close database connection for the current thread."""
        if hasattr(self._local, 'conn') and self._local.conn is not None:
            self._local.conn.close()
            self._local.conn = None



# --- Configuration Loader ---

class Config:
    """Configuration for the NSW Fuel Station App."""

    def __init__(self, db_path: Optional[str] = None):
        """Initialize configuration with default values.
        
        Args:
            db_path: Path to SQLite database file
        """
        self.data_dir = os.getenv('DATA_DIR', '.')
        if db_path is None:
            self.db_path = os.path.join(self.data_dir, "config.db")
        else:
            self.db_path = db_path

        self.influxdb_url: str = "http://localhost:8086"
        self.influxdb_token: str = ""
        self.influxdb_org: str = ""
        self.influxdb_bucket: str = "fuel_prices"
        
        self.fuel_api_client_id: str = ""
        self.fuel_api_client_secret: str = ""
        
        self.discord_webhook_url: str = ""
        self.discord_price_threshold: float = 5.0  # Default 5 cents increase
        
        self.mqtt_broker: str = ""
        self.mqtt_port: int = DEFAULT_MQTT_PORT
        self.mqtt_user: str = ""
        self.mqtt_password: str = ""
        self.mqtt_discovery_prefix: str = DEFAULT_MQTT_DISCOVERY_PREFIX
        
        self.stations: list[dict] = []
        self.alerts: list[dict] = []
        self.poll_interval: int = DEFAULT_POLL_INTERVAL
        self.cron_schedule: str = ""
        self.timezone: str = DEFAULT_TIMEZONE
        self.log_level: str = DEFAULT_LOG_LEVEL

        # Authentication Settings
        self.auth_enabled: bool = True
        self.webauthn_rp_id: str = "localhost"  # Should be the base domain for wildcard support
        self.webauthn_rp_name: str = "FuelApp"
        
        self.db: Optional[ConfigDatabase] = None
        self.version: str = self._load_version()

    def _load_version(self) -> str:
        """Load version from VERSION.txt."""
        try:
            version_file = Path(__file__).parent.parent / "VERSION.txt"
            if version_file.exists():
                with open(version_file, "r") as f:
                    return f.read().strip()
            return "unknown"
        except Exception as exc:
            _LOGGER.error("Failed to load version: %s", exc)
            return "unknown"

    def load_from_file(self, config_path: str) -> bool:
        """
        Load configuration.
        Priority: Database > YAML file
        
        Args:
            config_path: Path to the configuration YAML file
            
        Returns:
            True if successful, False otherwise
        """
        # Try loading from database first if it exists
        if Path(self.db_path).exists():
            if self.load_from_database():
                _LOGGER.info("Configuration loaded from database (ignoring YAML file)")
                return True
        
        try:
            config_file = Path(config_path)
            if not config_file.exists():
                _LOGGER.info("Configuration file not found: %s, will try database", config_path)
                return self.load_from_database()

            with open(config_file, 'r') as f:
                config_data = yaml.safe_load(f) or {}

            # Load InfluxDB configuration
            if 'influxdb' in config_data and isinstance(config_data['influxdb'], dict):
                influx_config = config_data['influxdb']
                self.influxdb_url = influx_config.get('url', self.influxdb_url)
                self.influxdb_token = influx_config.get('token', self.influxdb_token)
                self.influxdb_org = influx_config.get('org', self.influxdb_org)
                self.influxdb_bucket = influx_config.get('bucket', self.influxdb_bucket)
            
            # Load Fuel API configuration
            if 'fuel_api' in config_data and isinstance(config_data['fuel_api'], dict):
                api_config = config_data['fuel_api']
                self.fuel_api_client_id = api_config.get('client_id', self.fuel_api_client_id)
                self.fuel_api_client_secret = api_config.get('client_secret', self.fuel_api_client_secret)
            
            # Load Notification configuration
            if 'notifications' in config_data and isinstance(config_data['notifications'], dict):
                notif_config = config_data['notifications']
                if 'discord' in notif_config and isinstance(notif_config['discord'], dict):
                    discord_config = notif_config['discord']
                    self.discord_webhook_url = discord_config.get('webhook_url', self.discord_webhook_url)
                    self.discord_price_threshold = float(discord_config.get('price_threshold', self.discord_price_threshold))

            # Load MQTT configuration (optional in YAML)
            if 'mqtt' in config_data and isinstance(config_data['mqtt'], dict):
                mqtt_config = config_data['mqtt']
                self.mqtt_broker = mqtt_config.get('broker', self.mqtt_broker)
                self.mqtt_port = mqtt_config.get('port', self.mqtt_port)
                self.mqtt_user = mqtt_config.get('user', self.mqtt_user)
                self.mqtt_password = mqtt_config.get('password', self.mqtt_password)
                self.mqtt_discovery_prefix = mqtt_config.get('discovery_prefix', self.mqtt_discovery_prefix)

            # Load stations configuration (treat null/empty YAML block as empty list)
            if 'stations' in config_data:
                self.stations = config_data.get('stations') or []
                
                # Validate fuel types
                for station in self.stations:
                    fuel_types = station.get('fuel_types', [])
                    invalid_types = [
                        ft for ft in fuel_types 
                        if ft not in ALLOWED_FUEL_TYPES
                    ]
                    if invalid_types:
                        _LOGGER.warning(
                            "Station %s has invalid fuel types: %s",
                            station.get('station_id'),
                            invalid_types
                        )

            # Load other settings
            self.poll_interval = config_data.get('poll_interval', self.poll_interval)
            self.log_level = config_data.get('log_level', self.log_level)

            _LOGGER.info("Configuration loaded from %s", config_path)
            
            # Apply environment bootstrap overrides before migrating to a fresh database
            if not Path(self.db_path).exists():
                self.load_from_env(override=True)
                _LOGGER.info("Migrating configuration from YAML/env to database")
                self.migrate_to_database()
            
            return True

        except Exception as exc:
            _LOGGER.error("Failed to load configuration from file: %s", exc)
            # Try loading from database as fallback
            return self.load_from_database()
    
    def load_from_database(self) -> bool:
        """
        Load configuration from SQLite database.
        
        Returns:
            True if successful, False otherwise
        """
        try:
            if self.db is None:
                self.db = ConfigDatabase(self.db_path)
                if not self.db.connect():
                    _LOGGER.error("Failed to connect to database")
                    return False
            
            # Load settings
            settings = self.db.get_all_settings()
            
            # If database is empty, return False so YAML can be tried
            if not settings:
                _LOGGER.info("Database is empty")
                return False
            
            self.influxdb_url = settings.get('influxdb_url', self.influxdb_url)
            self.influxdb_token = settings.get('influxdb_token', self.influxdb_token)
            self.influxdb_org = settings.get('influxdb_org', self.influxdb_org)
            self.influxdb_bucket = settings.get('influxdb_bucket', self.influxdb_bucket)
            
            self.fuel_api_client_id = settings.get('fuel_api_client_id', self.fuel_api_client_id)
            self.fuel_api_client_secret = settings.get('fuel_api_client_secret', self.fuel_api_client_secret)
            
            self.discord_webhook_url = settings.get('discord_webhook_url', self.discord_webhook_url)
            try:
                self.discord_price_threshold = float(settings.get('discord_price_threshold', self.discord_price_threshold))
            except (ValueError, TypeError):
                pass
            
            # Load MQTT settings
            self.mqtt_broker = settings.get('mqtt_broker', self.mqtt_broker)
            try:
                self.mqtt_port = int(settings.get('mqtt_port', self.mqtt_port))
            except (ValueError, TypeError):
                pass
            self.mqtt_user = settings.get('mqtt_user', self.mqtt_user)
            self.mqtt_password = settings.get('mqtt_password', self.mqtt_password)
            self.mqtt_discovery_prefix = settings.get('mqtt_discovery_prefix', self.mqtt_discovery_prefix)
            
            # Parse poll_interval with error handling
            try:
                self.poll_interval = int(settings.get('poll_interval', self.poll_interval))
            except (ValueError, TypeError):
                _LOGGER.warning("Invalid poll_interval in database, using default: %d", self.poll_interval)
            
            self.cron_schedule = settings.get('cron_schedule', self.cron_schedule)
            self.timezone = settings.get('timezone', self.timezone)
            self.log_level = settings.get('log_level', self.log_level)
            
            # Auth settings
            self.auth_enabled = settings.get('auth_enabled', 'true').lower() == 'true'
            self.webauthn_rp_id = settings.get('webauthn_rp_id', self.webauthn_rp_id)
            self.webauthn_rp_name = settings.get('webauthn_rp_name', self.webauthn_rp_name)

            # Load stations and alerts
            self.stations = self.db.get_stations()
            self.alerts = self.db.get_alerts()
            
            _LOGGER.info("Configuration loaded from database")
            return True
            
        except Exception as exc:
            _LOGGER.error("Failed to load configuration from database: %s", exc)
            return False
    
    def migrate_to_database(self) -> bool:
        """
        Migrate current configuration to SQLite database.
        
        Returns:
            True if successful, False otherwise
        """
        try:
            if not self.save_to_database():
                return False

            # Save stations
            for station in self.stations:
                self.db.add_station(
                    station['station_id'],
                    station['fuel_types'],
                    station.get('au_state', 'NSW'),
                    station.get('discount', 0.0)
                )
            
            _LOGGER.info("Configuration migrated to database successfully")
            return True
            
        except Exception as exc:
            _LOGGER.error("Failed to migrate configuration to database: %s", exc)
            return False
    
    def save_to_database(self) -> bool:
        """
        Save current configuration to database.
        
        Returns:
            True if successful, False otherwise
        """
        if not self.db:
            self.db = ConfigDatabase(self.db_path)
            if not self.db.connect():
                return False
        
        try:
            all_settings = {
                'influxdb_url': self.influxdb_url,
                'influxdb_token': self.influxdb_token,
                'influxdb_org': self.influxdb_org,
                'influxdb_bucket': self.influxdb_bucket,
                'fuel_api_client_id': self.fuel_api_client_id,
                'fuel_api_client_secret': self.fuel_api_client_secret,
                'discord_webhook_url': self.discord_webhook_url,
                'discord_price_threshold': str(self.discord_price_threshold),
                'mqtt_broker': self.mqtt_broker,
                'mqtt_port': str(self.mqtt_port),
                'mqtt_user': self.mqtt_user,
                'mqtt_password': self.mqtt_password,
                'mqtt_discovery_prefix': self.mqtt_discovery_prefix,
                'poll_interval': str(self.poll_interval),
                'cron_schedule': self.cron_schedule,
                'timezone': self.timezone,
                'log_level': self.log_level,
                'auth_enabled': 'true' if self.auth_enabled else 'false',
                'webauthn_rp_id': self.webauthn_rp_id,
                'webauthn_rp_name': self.webauthn_rp_name,
            }
            if not self.db.set_settings(all_settings):
                return False

            _LOGGER.info("Configuration saved to database")
            return True
            
        except Exception as exc:
            _LOGGER.error("Failed to save configuration to database: %s", exc)
            return False

    def load_from_env(self, override: bool = True):
        """Load configuration from environment variables.

        Args:
            override: When True, env vars override existing values. When False,
                      env vars only populate fields that are currently empty/unset
                      (so SQLite remains the single source of truth after bootstrap).
        """
        load_dotenv()

        def _apply(attr: str, env_key: str):
            val = os.getenv(env_key)
            if val and (override or not getattr(self, attr)):
                setattr(self, attr, val)

        _apply('influxdb_url', 'INFLUXDB_URL')
        _apply('influxdb_token', 'INFLUXDB_TOKEN')
        _apply('influxdb_org', 'INFLUXDB_ORG')
        _apply('influxdb_bucket', 'INFLUXDB_BUCKET')

        _apply('fuel_api_client_id', 'FUEL_API_CLIENT_ID')
        _apply('fuel_api_client_secret', 'FUEL_API_CLIENT_SECRET')

        _apply('mqtt_broker', 'MQTT_BROKER')
        if os.getenv('MQTT_PORT') and (override or not self.mqtt_port):
            try:
                self.mqtt_port = int(os.getenv('MQTT_PORT'))
            except ValueError:
                pass
        _apply('mqtt_user', 'MQTT_USER')
        _apply('mqtt_password', 'MQTT_PASSWORD')
        _apply('mqtt_discovery_prefix', 'MQTT_DISCOVERY_PREFIX')

        _apply('timezone', 'TIMEZONE')
        _apply('cron_schedule', 'CRON_SCHEDULE')

        _LOGGER.debug("Environment variables loaded (override=%s)", override)

    def validate(self) -> bool:
        """
        Validate the configuration.
        
        Returns:
            True if configuration is valid, False otherwise
        """
        errors = []

        if not self.influxdb_url:
            errors.append("InfluxDB URL is required")
        if not self.influxdb_token:
            errors.append("InfluxDB token is required")
        if not self.influxdb_org:
            errors.append("InfluxDB organization is required")
        if not self.influxdb_bucket:
            errors.append("InfluxDB bucket is required")

        if not self.stations:
            _LOGGER.warning("No stations configured yet; scheduler will remain idle until stations are added")
        else:
            for station in self.stations:
                if 'station_id' not in station:
                    errors.append("Station missing 'station_id'")
                if 'fuel_types' not in station or not station['fuel_types']:
                    errors.append(
                        f"Station {station.get('station_id', 'unknown')} "
                        "must have at least one fuel type"
                    )

        if errors:
            for error in errors:
                _LOGGER.error("Configuration error: %s", error)
            return False

        _LOGGER.info("Configuration validated successfully")
        return True