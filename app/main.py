"""Main application for NSW Fuel Station price monitoring."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from croniter import croniter

from .config import Config, setup_logging
from .data import FuelDataFetcher, InfluxDBWriter
from .mqtt import MQTTClient
from .notifications import DiscordClient

_LOGGER = logging.getLogger(__name__)

# Global flag for graceful shutdown
running = True


def signal_handler(signum, frame):
    """Handle shutdown signals."""
    global running
    _LOGGER.info("Shutdown signal received, stopping...")
    running = False


class FuelApp:
    """Main application class for NSW Fuel Station monitoring."""

    def __init__(self, config: Config):
        """Initialize the fuel application."""
        self.config = config
        self.fetcher = FuelDataFetcher(
            client_id=config.fuel_api_client_id,
            client_secret=config.fuel_api_client_secret
        )
        self.writer = InfluxDBWriter(
            url=config.influxdb_url,
            token=config.influxdb_token,
            org=config.influxdb_org,
            bucket=config.influxdb_bucket
        )
        self._influx_sig = (
            config.influxdb_url,
            config.influxdb_token,
            config.influxdb_org,
            config.influxdb_bucket,
        )
        self.mqtt = MQTTClient(config)
        self._mqtt_sig = (
            config.mqtt_broker,
            config.mqtt_port,
            config.mqtt_user,
            config.mqtt_password,
            config.mqtt_discovery_prefix,
        )
        self.notifications = DiscordClient(config.discord_webhook_url)
        self.connected = False
        self.last_prices = {}

    def connect(self) -> bool:
        """Connect to InfluxDB."""
        self.connected = self.writer.connect()
        if self.connected:
            _LOGGER.info("Connected to InfluxDB, loading price cache...")
            self.last_prices = self.writer.get_last_prices()
            _LOGGER.info("Loaded %d cached prices", len(self.last_prices))
        return self.connected

    def fetch_and_store(self):
        """Fetch fuel prices and store them in InfluxDB and publish to MQTT."""
        # Reload configuration first so updated InfluxDB / MQTT / station settings apply dynamically
        if self.config.db:
            try:
                self.config.load_from_database()
                self.fetcher.client_id = self.config.fuel_api_client_id
                self.fetcher.client_secret = self.config.fuel_api_client_secret
                self.notifications.webhook_url = self.config.discord_webhook_url

                # Re-initialize InfluxDB writer if connection settings changed in DB
                new_influx_sig = (
                    self.config.influxdb_url,
                    self.config.influxdb_token,
                    self.config.influxdb_org,
                    self.config.influxdb_bucket,
                )
                if new_influx_sig != self._influx_sig:
                    _LOGGER.info("InfluxDB configuration changed, reconnecting writer...")
                    self.writer.close()
                    self.writer = InfluxDBWriter(
                        url=self.config.influxdb_url,
                        token=self.config.influxdb_token,
                        org=self.config.influxdb_org,
                        bucket=self.config.influxdb_bucket,
                    )
                    self._influx_sig = new_influx_sig
                    self.connect()

                # Re-initialize MQTT client if broker settings changed in DB
                new_mqtt_sig = (
                    self.config.mqtt_broker,
                    self.config.mqtt_port,
                    self.config.mqtt_user,
                    self.config.mqtt_password,
                    self.config.mqtt_discovery_prefix,
                )
                if new_mqtt_sig != self._mqtt_sig:
                    _LOGGER.info("MQTT configuration changed, reconnecting client...")
                    if self.mqtt:
                        self.mqtt.close()
                    self.mqtt = MQTTClient(self.config)
                    self._mqtt_sig = new_mqtt_sig
            except Exception as e:
                _LOGGER.error("Failed to reload configuration: %s", e)

        if not self.connected:
            _LOGGER.warning("Not connected to InfluxDB, attempting reconnect...")
            if not self.connect():
                _LOGGER.error("Reconnect to InfluxDB failed, skipping update")
                return

        if not self.config.stations:
            _LOGGER.info("No stations configured, skipping update cycle")
            return

        _LOGGER.info("Starting fuel price update cycle")
        
        # Fetch data from NSW/TAS Fuel API
        data = self.fetcher.fetch_station_price_data(self.config.stations)
        
        if data is None:
            _LOGGER.error("Failed to fetch fuel price data")
            return

        # Prepare station IDs and fuel types
        station_ids = [s['station_id'] for s in self.config.stations]
        fuel_types_by_station = {
            s['station_id']: s['fuel_types'] 
            for s in self.config.stations
        }
        discounts_by_station = {
            s['station_id']: s.get('discount', 0.0)
            for s in self.config.stations
        }

        # Filter for InfluxDB: Only write if price has changed
        updates_by_station = {}
        pending_prices = {}
        price_alerts_triggered = []
        
        # Map alerts for easier lookup: (station_id, fuel_type) -> threshold
        alert_map = {
            (a['station_id'], a['fuel_type']): a['threshold']
            for a in self.config.alerts if a['enabled']
        }

        for station_id in station_ids:
            station_updates = []
            fuel_types = fuel_types_by_station.get(station_id, [])
            station_info = data.stations.get(station_id)
            if station_info and self.config.db:
                self.config.db.update_station_metadata(
                    station_id,
                    station_info.name,
                    getattr(station_info, 'address', '') or '',
                )
            discount = discounts_by_station.get(station_id, 0.0)
            
            for fuel_type in fuel_types:
                price_obj = data.prices.get((station_id, fuel_type))
                if price_obj:
                    # Apply discount to current price
                    raw_price = float(price_obj.price)
                    current_price = raw_price - discount
                    
                    # Update price_obj so it's used correctly by InfluxDBWriter and MQTT
                    price_obj.price = current_price
                    
                    last_price = self.last_prices.get((station_id, fuel_type))
                    
                    # Check if changed (using epsilon for float) or if it is the first time we see it
                    if last_price is None or abs(current_price - last_price) > 0.001:
                        station_updates.append(fuel_type)
                        
                        # Check for price increase alerts (only if we have a previous price to compare with)
                        if last_price is not None:
                            increase = current_price - last_price
                            
                            # Priority: 
                            # 1. Explicit alert threshold
                            # 2. Global threshold (if no explicit alert, webhook is set, and global threshold > 0)
                            threshold = alert_map.get((station_id, fuel_type))
                            if threshold is None and self.config.discord_webhook_url:
                                if self.config.discord_price_threshold > 0:
                                    # If no specific alert, use global threshold as fallback (if enabled)
                                    threshold = self.config.discord_price_threshold
                            
                            if threshold is not None and increase >= threshold:
                                price_alerts_triggered.append({
                                    'station_name': station_info.name if station_info else f"Station {station_id}",
                                    'fuel_type': fuel_type,
                                    'old_price': last_price,
                                    'new_price': current_price,
                                    'increase': increase
                                })
                            
                        pending_prices[(station_id, fuel_type)] = current_price
            
            if station_updates:
                updates_by_station[station_id] = station_updates

        # Prune stale keys for removed stations/fuel types and build effective prices for averages
        active_keys = {
            (sid, ftype)
            for sid, ftypes in fuel_types_by_station.items()
            for ftype in ftypes
        }
        self.last_prices = {k: v for k, v in self.last_prices.items() if k in active_keys}
        effective_prices = {**self.last_prices, **pending_prices}

        # Compute average prices for monitored stations & active fuel types unconditionally for MQTT
        avg_prices = {}
        avg_counts = {}
        for (sid, ftype), price in effective_prices.items():
            if ftype in fuel_types_by_station.get(sid, []):
                avg_prices[ftype] = avg_prices.get(ftype, 0.0) + price
                avg_counts[ftype] = avg_counts.get(ftype, 0) + 1
                
        averages = {ftype: round(avg_prices[ftype] / avg_counts[ftype], 1) for ftype in avg_prices if avg_counts[ftype] > 0}

        # Write to InfluxDB only if there are updates; only commit cache on write success
        if updates_by_station:
            success = self.writer.write_fuel_prices(
                data,
                list(updates_by_station.keys()),
                updates_by_station
            )

            if success:
                self.last_prices.update(pending_prices)
                _LOGGER.info("Fuel price update completed successfully (wrote changes for %d stations)", len(updates_by_station))
                
                if averages:
                    self.writer.write_average_prices(averages)
                    
            else:
                _LOGGER.error("Failed to write fuel prices to InfluxDB; retaining previous cache for retry")
        else:
            _LOGGER.info("No price changes detected, skipping InfluxDB write")

        # Send price alerts to Discord
        if price_alerts_triggered and self.notifications.webhook_url:
            _LOGGER.info("Triggering %d price alerts to Discord", len(price_alerts_triggered))
            
            # Group alerts into a single message
            lines = ["🚨 **Fuel Price Increase Alert** 🚨", ""]
            for alert in price_alerts_triggered:
                lines.append(
                    f"**{alert['station_name']}** ({alert['fuel_type']}): "
                    f"`{alert['old_price']:.1f}` ➔ `{alert['new_price']:.1f}` "
                    f"(**+{alert['increase']:.1f}¢**)"
                )
            
            message = "\n".join(lines)
            self.notifications.send_notification(message)
            
        # Publish to MQTT (Always publish current state to ensure HA is in sync)
        if self.mqtt and self.mqtt.connected:
            _LOGGER.info("Publishing to MQTT")
            
            # Publish Average Prices
            all_monitored_fuel_types = set()
            for sid, ftypes in fuel_types_by_station.items():
                if sid in station_ids:
                    all_monitored_fuel_types.update(ftypes)
                    
            if all_monitored_fuel_types:
                self.mqtt.publish_discovery(
                    0, 
                    "Average Prices", 
                    list(all_monitored_fuel_types),
                    "NSW",
                    None,
                    None
                )
                for fuel_type, avg_price in averages.items():
                    self.mqtt.publish_state(0, fuel_type, avg_price)
                    
                    attributes = {
                        "station_id": 0,
                        "station_name": "Average Prices",
                        "address": "Global",
                        "brand": "Average",
                        "state": "NSW",
                        "discount": 0.0,
                        "latitude": None,
                        "longitude": None,
                        "last_updated": datetime.now(timezone.utc).isoformat()
                    }
                    self.mqtt.publish_attributes(0, fuel_type, attributes)

            for station_id in station_ids:
                station = data.stations.get(station_id)
                if station:
                    fuel_types = fuel_types_by_station.get(station_id, [])
                    
                    # Publish Discovery (Idempotent)
                    self.mqtt.publish_discovery(
                        station_id, 
                        station.name, 
                        fuel_types,
                        station.au_state,
                        getattr(station, 'latitude', None),
                        getattr(station, 'longitude', None)
                    )
                    
                    # Publish States and Attributes
                    for fuel_type in fuel_types:
                        price_obj = data.prices.get((station_id, fuel_type))
                        if price_obj is not None:
                            self.mqtt.publish_state(station_id, fuel_type, price_obj.price)
                            
                            # Publish Attributes
                            attributes = {
                                "station_id": station_id,
                                "station_name": station.name,
                                "address": station.address,
                                "brand": station.brand,
                                "state": station.au_state,
                                "discount": discounts_by_station.get(station_id, 0.0),
                                "latitude": getattr(station, 'latitude', None),
                                "longitude": getattr(station, 'longitude', None),
                                "last_updated": price_obj.last_updated.isoformat() if hasattr(price_obj, 'last_updated') and price_obj.last_updated else None
                            }
                            self.mqtt.publish_attributes(station_id, fuel_type, attributes)

    def run_once(self):
        """Run a single update cycle."""
        if not self.connect():
            _LOGGER.error("Failed to connect to InfluxDB")
            return False

        self.fetch_and_store()
        self.writer.close()
        self.mqtt.close()
        return True

    def run_scheduled(self):
        """Run the application with scheduled updates."""
        global running
        while running and not self.connect():
            _LOGGER.error("Failed to connect to InfluxDB, retrying in 15s...")
            for _ in range(15):
                if not running:
                    return
                time.sleep(1.0)
        if not running:
            return

        # Set timezone for the process
        if self.config.timezone:
            os.environ['TZ'] = self.config.timezone
            if hasattr(time, 'tzset'):
                time.tzset()
            _LOGGER.info("Timezone set to %s", self.config.timezone)

        _LOGGER.info("Starting scheduled monitoring")

        # Run once immediately
        self.fetch_and_store()

        # Main loop (supports dynamic switching between cron and interval modes)
        last_tz = self.config.timezone
        try:
            while running:
                # Re-apply timezone if updated in DB
                if self.config.timezone and self.config.timezone != last_tz:
                    os.environ['TZ'] = self.config.timezone
                    if hasattr(time, 'tzset'):
                        time.tzset()
                    last_tz = self.config.timezone
                    _LOGGER.info("Timezone updated to %s", self.config.timezone)

                if self.config.cron_schedule:
                    # Cron mode
                    try:
                        now = datetime.now()
                        cron_iter = croniter(self.config.cron_schedule, now)
                        next_run = cron_iter.get_next(datetime)
                        sleep_seconds = (next_run - now).total_seconds()
                        _LOGGER.info("Next run scheduled for %s (Cron: %s)", next_run, self.config.cron_schedule)
                    except Exception as e:
                        _LOGGER.error("Error in cron scheduling: %s", e)
                        sleep_seconds = 60  # Prevent tight loop on error
                else:
                    # Interval mode
                    interval = max(1, int(self.config.poll_interval or 60))
                    sleep_seconds = interval * 60
                    _LOGGER.info("Next run in %d minutes", interval)

                # Sleep in small chunks to allow graceful shutdown
                while sleep_seconds > 0 and running:
                    sleep_chunk = min(sleep_seconds, 1.0)
                    time.sleep(sleep_chunk)
                    sleep_seconds -= sleep_chunk

                if running:
                    self.fetch_and_store()
                        
        except KeyboardInterrupt:
            _LOGGER.info("Keyboard interrupt received")
        finally:
            _LOGGER.info("Shutting down...")
            self.writer.close()
            self.mqtt.close()


def main():
    """Main entry point for the application."""
    parser = argparse.ArgumentParser(
        description='NSW Fuel Station Price Monitor with InfluxDB'
    )
    parser.add_argument(
        '-c', '--config',
        default='config.yaml',
        help='Path to configuration file (default: config.yaml)'
    )
    parser.add_argument(
        '--once',
        action='store_true',
        help='Run once and exit (no scheduling)'
    )
    parser.add_argument(
        '--web',
        action='store_true',
        help='Run web UI server'
    )
    parser.add_argument(
        '--host',
        default='0.0.0.0',
        help='Web server host (default: 0.0.0.0)'
    )
    parser.add_argument(
        '--port',
        default=5000,
        type=int,
        help='Web server port (default: 5000)'
    )
    parser.add_argument(
        '--log-level',
        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'],
        help='Override log level from config'
    )

    args = parser.parse_args()

    # Load configuration
    config = Config()
    db_existed = Path(config.db_path).exists()
    
    if not config.load_from_file(args.config):
        print(f"Error: Failed to load configuration from {args.config}")
        print(f"Please create a config file based on config.yaml.example")
        sys.exit(1)

    # Apply env vars only for missing fields when DB already existed, keeping SQLite authoritative
    config.load_from_env(override=not db_existed)

    # Override log level if specified
    if args.log_level:
        config.log_level = args.log_level

    # Setup logging
    setup_logging(config.log_level)

    _LOGGER.info("NSW Fuel Station App starting...")

    # Validate configuration
    if not config.validate():
        _LOGGER.error("Invalid configuration, exiting")
        sys.exit(1)

    # Setup signal handlers for graceful shutdown
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    # Create and run the application
    app = FuelApp(config)

    if args.web:
        _LOGGER.info("Starting web UI server on %s:%d", args.host, args.port)
        from .web import run_web_app
        run_web_app(config, host=args.host, port=args.port, debug=False)
    elif args.once:
        _LOGGER.info("Running in single-shot mode")
        success = app.run_once()
        sys.exit(0 if success else 1)
    else:
        app.run_scheduled()


if __name__ == '__main__':
    main()
