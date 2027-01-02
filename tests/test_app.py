"""Comprehensive unit and integration tests for FuelApp."""

from __future__ import annotations

import io
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.config import Config, ConfigDatabase
from app.data import (
    CachedPrice,
    CachedStation,
    InfluxDBReader,
    InfluxDBWriter,
    StationPriceData,
    is_safe_influx_identifier,
)
from app.main import FuelApp
from app.mqtt import MQTTClient
from app.notifications import DiscordClient, is_valid_discord_webhook_url
import app.web as web_module


# --- ConfigDatabase & Config Tests ---


def test_config_database_connection_reuse_and_foreign_keys(tmp_path):
    db_path = str(tmp_path / "test.db")
    cfg = Config(db_path=db_path)
    assert cfg.save_to_database() is True

    first_db = cfg.db
    first_conn = first_db.conn

    # Reloading from database must reuse the existing ConfigDatabase and connection
    assert cfg.load_from_database() is True
    assert cfg.db is first_db
    assert cfg.db.conn is first_conn

    # Foreign keys must be enabled (PRAGMA foreign_keys = 1)
    fk_status = cfg.db.conn.execute("PRAGMA foreign_keys").fetchone()[0]
    assert fk_status == 1

    # Cascade delete on webauthn_credentials when user is deleted
    uid = cfg.db.create_user("alice", "hash")
    assert uid is not None
    assert cfg.db.add_credential(uid, b"cred1", b"pubkey1", 0, "[]") is True
    assert len(cfg.db.get_credentials_by_user(uid)) == 1
    cfg.db.conn.execute("DELETE FROM users WHERE id = ?", (uid,))
    cfg.db.conn.commit()
    assert cfg.db.get_credentials_by_user(uid) == []

    cfg.db.close()


def test_create_first_user_is_atomic(tmp_path):
    db = ConfigDatabase(str(tmp_path / "first_user.db"))
    assert db.connect() is True
    uid1 = db.create_first_user("admin1", "hash1")
    uid2 = db.create_first_user("admin2", "hash2")
    assert uid1 is not None
    assert uid2 is None
    assert db.get_user_count() == 1
    db.close()


def test_rate_limiter_enforces_limit(tmp_path):
    db = ConfigDatabase(str(tmp_path / "ratelimit.db"))
    assert db.connect() is True
    assert db.check_rate_limit("login:1.2.3.4:admin", max_attempts=2, window_seconds=60) is True
    assert db.check_rate_limit("login:1.2.3.4:admin", max_attempts=2, window_seconds=60) is True
    assert db.check_rate_limit("login:1.2.3.4:admin", max_attempts=2, window_seconds=60) is False
    db.close()


def test_station_metadata_persistence(tmp_path):
    db = ConfigDatabase(str(tmp_path / "stations.db"))
    assert db.connect() is True
    assert db.add_station(350, ["P98", "E10"], "NSW", 4.0, station_name="Shell Sydney") is True
    stations = db.get_stations()
    assert len(stations) == 1
    assert stations[0]["station_name"] == "Shell Sydney"

    assert db.update_station_metadata(350, "Shell Sydney Updated", "123 George St") is True
    stations = db.get_stations()
    assert stations[0]["station_name"] == "Shell Sydney Updated"
    assert stations[0]["station_address"] == "123 George St"
    db.close()


# --- InfluxDBWriter Tests ---


def test_influxdb_writer_close():
    writer = InfluxDBWriter("http://localhost:8086", "tok", "org", "bucket")
    mock_client = MagicMock()
    writer.client = mock_client
    writer.write_api = MagicMock()
    writer.close()
    mock_client.close.assert_called_once()
    assert writer.client is None
    assert writer.write_api is None


# --- Discord SSRF Validation Tests ---


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://discord.com/api/webhooks/123456/abcdef", True),
        ("https://discordapp.com/api/webhooks/123456/abcdef", True),
        ("https://ptb.discord.com/api/webhooks/123/xyz", True),
        ("http://discord.com/api/webhooks/123456/abcdef", False),  # HTTP disallowed
        ("http://169.254.169.254/latest/meta-data/", False),       # AWS metadata SSRF
        ("http://localhost:8086/api/v2/write", False),             # Internal SSRF
        ("https://evil.com/api/webhooks/123/abc", False),          # Wrong host
        ("https://discord.com/not-a-webhook", False),              # Wrong path
        ("", False),
    ],
)
def test_discord_webhook_ssrf_validation(url, expected):
    assert is_valid_discord_webhook_url(url) is expected


def test_discord_client_refuses_invalid_url():
    client = DiscordClient("http://127.0.0.1:8086/secret")
    assert client.send_notification("hello") is False


# --- FuelApp Core Logic Tests ---


def test_fuelapp_averages_exclude_removed_fuel_types_and_reloads_mqtt(tmp_path):
    cfg = Config(db_path=str(tmp_path / "fuelapp.db"))
    cfg.data_dir = str(tmp_path)
    cfg.save_to_database()
    cfg.db.add_station(100, ["P98"], "NSW", 4.0)
    cfg.load_from_database()

    with patch("app.main.MQTTClient") as mock_mqtt_cls:
        mock_mqtt_instance = MagicMock()
        mock_mqtt_instance.connected = False
        mock_mqtt_cls.return_value = mock_mqtt_instance

        app = FuelApp(cfg)
        app.connected = True
        app.writer = MagicMock()
        app.writer.write_fuel_prices.return_value = True
        app.writer.write_average_prices.return_value = True

        # Pre-seed last_prices with a removed fuel type (E10) on station 100
        app.last_prices = {(100, "E10"): 180.0, (100, "P98"): 210.0}

        station_obj = SimpleNamespace(
            code=100, name="Test Station", address="1 Main St", brand="BP", au_state="NSW"
        )
        price_obj = SimpleNamespace(station_code=100, fuel_type="P98", price=224.0, last_updated=None)
        app.fetcher = MagicMock()
        app.fetcher.fetch_station_price_data.return_value = StationPriceData(
            stations={100: station_obj},
            prices={(100, "P98"): price_obj},
        )

        # Change MQTT broker in DB to trigger reload
        cfg.db.set_setting("mqtt_broker", "192.168.1.50")

        app.fetch_and_store()

        # Discount (4.0) applied: 224.0 - 4.0 = 220.0
        # Only active fuel type P98 should be in averages (removed E10 excluded)
        app.writer.write_average_prices.assert_called_once_with({"P98": 220.0})

        # Station metadata persisted back to SQLite
        stations = cfg.db.get_stations()
        assert stations[0]["station_name"] == "Test Station"
        assert stations[0]["station_address"] == "1 Main St"

        # MQTT client closed and re-initialized on broker change
        mock_mqtt_instance.close.assert_called_once()
        assert mock_mqtt_cls.call_count == 2


# --- Flask Web UI & API Tests ---


@pytest.fixture
def web_client(tmp_path):
    cfg = Config(db_path=str(tmp_path / "web.db"))
    cfg.data_dir = str(tmp_path)
    cfg.save_to_database()
    cfg.load_from_database()

    web_module.app.config["TESTING"] = True
    web_module.app.config["WTF_CSRF_ENABLED"] = False
    if not getattr(web_module.app, "login_manager", None):
        web_module.login_manager.init_app(web_module.app)
    web_module.init_app(cfg)

    with web_module.app.test_client() as client:
        yield client, cfg


def _create_and_login(client):
    resp = client.post(
        "/setup",
        data={"username": "admin", "password": "strongpassword", "confirm_password": "strongpassword"},
        follow_redirects=False,
    )
    assert resp.status_code == 302


def test_healthz_unauthenticated(web_client):
    client, _ = web_client
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}
    assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"


def test_station_crud_and_validation_across_workers(web_client):
    client, cfg = web_client
    _create_and_login(client)

    # Reject station_id <= 0 (reserved for Average Prices)
    r = client.post("/api/stations", json={"station_id": 0, "fuel_types": ["P98"]})
    assert r.status_code == 400

    # Reject negative discount
    r = client.post("/api/stations", json={"station_id": 350, "fuel_types": ["P98"], "discount": -2.0})
    assert r.status_code == 400

    # Add valid station
    r = client.post(
        "/api/stations",
        json={"station_id": 350, "au_state": "NSW", "station_name": "Metro Fuel", "fuel_types": ["P98"], "discount": 4.0},
    )
    assert r.status_code == 201

    # Simulate another Gunicorn worker with stale empty in-memory config.stations
    cfg.stations = []
    r = client.put(
        "/api/stations/350",
        json={"au_state": "NSW", "fuel_types": ["P98", "E10"], "discount": 2.0},
    )
    assert r.status_code == 200

    # GET /api/stations reads cached name from SQLite without live API call
    r = client.get("/api/stations")
    assert r.status_code == 200
    stations = r.get_json()["stations"]
    assert len(stations) == 1
    assert stations[0]["station_name"] == "Metro Fuel"
    assert stations[0]["fuel_types"] == ["P98", "E10"]


def test_config_validation_rejects_bad_cron_timezone_and_ssrf(web_client):
    client, _ = web_client
    _create_and_login(client)

    assert client.put("/api/config", json={"cron_schedule": "not a cron"}).status_code == 400
    assert client.put("/api/config", json={"timezone": "Mars/Olympus"}).status_code == 400
    assert client.put("/api/config", json={"discord_webhook_url": "http://169.254.169.254/meta"}).status_code == 400
    assert client.put("/api/config", json={"influxdb_url": "--help"}).status_code == 400

    # Valid updates succeed
    r = client.put(
        "/api/config",
        json={"cron_schedule": "0 * * * *", "timezone": "Australia/Sydney"},
    )
    assert r.status_code == 200


def test_backup_download_and_restore_zip_slip_blocked(web_client, tmp_path):
    client, cfg = web_client
    _create_and_login(client)

    # Create a sibling directory sharing prefix with 'backups'
    sibling = tmp_path / "backups_evil"
    sibling.mkdir()
    (sibling / "secret.zip").write_bytes(b"secret")

    # Attempt traversal to sibling directory
    r = client.get("/api/backup/download/..%2Fbackups_evil%2Fsecret.zip")
    assert r.status_code in (400, 404)

    # Attempt Zip Slip upload on /api/restore
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../../escaped.txt", "pwned")
    buf.seek(0)

    r = client.post(
        "/api/restore",
        data={"file": (buf, "evil.zip")},
        content_type="multipart/form-data",
    )
    assert r.status_code == 400
    assert "unsafe paths" in r.get_json()["error"].lower()


# --- Extended Coverage: Flux Safety, Cross-Worker Config, Trends, History, Auth, MQTT v2 ---


@pytest.mark.parametrize(
    "ident,expected",
    [
        ("fuel_prices", True),
        ("my-org.1", True),
        ('fuel_prices") |> drop()', False),
        ("bucket with spaces", False),
        ("", False),
    ],
)
def test_influx_identifier_validation(ident, expected):
    assert is_safe_influx_identifier(ident) is expected


def test_update_config_does_not_clobber_other_workers_and_rejects_flux_injection(web_client):
    client, cfg = web_client
    _create_and_login(client)

    # Reject Flux injection in bucket name
    r = client.put("/api/config", json={"influxdb_bucket": 'fuel_prices") |> yield()'})
    assert r.status_code == 400

    # Simulate another worker updating mqtt_broker directly in SQLite
    cfg.db.set_setting("mqtt_broker", "10.0.0.99")
    # Current worker still has stale empty cfg.mqtt_broker in memory
    cfg.mqtt_broker = ""

    # Updating an unrelated setting must NOT overwrite mqtt_broker in SQLite
    r = client.put("/api/config", json={"discord_price_threshold": 7.5, "auth_enabled": False})
    assert r.status_code == 200
    assert cfg.db.get_setting("mqtt_broker") == "10.0.0.99"
    assert cfg.db.get_setting("discord_price_threshold") == "7.5"
    # auth_enabled cannot be disabled via API
    assert cfg.auth_enabled is True


def test_compute_trend_and_current_prices_includes_new_stations(web_client):
    client, cfg = web_client
    _create_and_login(client)

    assert web_module._compute_trend(210.0, [210.0, 205.0]) == "up"
    assert web_module._compute_trend(200.0, [200.0, 205.0]) == "down"
    assert web_module._compute_trend(200.0, [200.0, 200.0]) == "stable"
    assert web_module._compute_trend(200.0, []) == "unknown"

    cfg.db.add_station(101, ["P98"], "NSW", 0.0, station_name="Existing Station")
    cfg.db.add_station(202, ["E10"], "NSW", 0.0, station_name="Brand New Station")

    cached = StationPriceData(
        stations={101: CachedStation(101, "Existing Station", "1 Rd", "NSW")},
        prices={(101, "P98"): CachedPrice(101, "P98", 220.0, None)},
    )
    history = {(101, "P98"): [220.0, 215.0], (0, "P98"): [220.0, 215.0]}

    with patch.object(web_module.influx_reader, "get_current_and_recent_prices", return_value=(cached, history)):
        r = client.get("/api/prices/current")
        assert r.status_code == 200
        payload = r.get_json()
        by_id = {s["station_id"]: s for s in payload["prices"]}
        assert 101 in by_id and by_id[101]["trends"]["P98"] == "up"
        # Newly added station must still appear immediately with empty prices
        assert 202 in by_id and by_id[202]["station_name"] == "Brand New Station"
        assert by_id[202]["prices"] == {}
        assert payload["average_trends"]["P98"] == "up"
        assert "Content-Security-Policy" in r.headers


def test_price_history_downsampling_and_validation(web_client):
    client, _ = web_client
    _create_and_login(client)

    assert client.get("/api/prices/history?days=999").status_code == 400
    assert client.get("/api/prices/history?fuel_type=INVALID").status_code == 400

    reader = InfluxDBReader()
    mock_client = MagicMock()
    mock_query_api = MagicMock()
    mock_query_api.query.return_value = []
    mock_client.query_api.return_value = mock_query_api
    reader._client = mock_client
    reader._sig = ("http://localhost:8086", "tok", "org")

    reader.get_price_history("http://localhost:8086", "tok", "org", "fuel_prices", days=90)
    executed_flux = mock_query_api.query.call_args[0][0]
    assert "aggregateWindow(every: 6h, fn: mean, createEmpty: false)" in executed_flux


def test_update_password_and_webauthn_error_handling(web_client):
    client, _ = web_client
    _create_and_login(client)

    # Wrong current password -> 401
    r = client.put("/api/config/password", json={"current_password": "wrong", "new_password": "newstrongpassword"})
    assert r.status_code == 401

    # Too short -> 400
    r = client.put("/api/config/password", json={"current_password": "strongpassword", "new_password": "short"})
    assert r.status_code == 400

    # Valid update -> 200
    r = client.put("/api/config/password", json={"current_password": "strongpassword", "new_password": "newstrongpassword"})
    assert r.status_code == 200

    # WebAuthn login complete with expired/missing session -> 400 (never 500)
    r = client.post("/api/webauthn/login/complete", json={"id": "abc"})
    assert r.status_code == 400


def test_mqtt_v2_callbacks_and_discovery(tmp_path):
    cfg = Config(db_path=str(tmp_path / "mqtt.db"))
    cfg.mqtt_broker = ""  # skip live socket connect
    mqtt_client = MQTTClient(cfg)
    mqtt_client.client = MagicMock()

    ok_rc = SimpleNamespace(is_failure=False)
    fail_rc = SimpleNamespace(is_failure=True)

    mqtt_client._on_connect(mqtt_client.client, None, None, ok_rc, None)
    assert mqtt_client.connected is True

    mqtt_client.publish_discovery(350, 'Shell "Sydney"', ["P98"], "NSW")
    mqtt_client.client.publish.assert_called_once()
    topic, payload_str = mqtt_client.client.publish.call_args[0][:2]
    assert topic == "homeassistant/sensor/fuelapp/fuelapp_350_P98/config"
    assert '"name": "Shell Sydney"' in payload_str

    mqtt_client._on_connect(mqtt_client.client, None, None, fail_rc, None)
    assert mqtt_client.connected is False


# --- Audit Regression & Security Hardening Tests ---


def test_fresh_yaml_with_null_stations_boots_and_validates(tmp_path):
    yaml_file = tmp_path / "config.yaml"
    yaml_file.write_text(
        "influxdb:\n"
        "  url: 'http://influxdb:8086'\n"
        "  token: 'tok'\n"
        "  org: 'fuelapp'\n"
        "  bucket: 'fuel_prices'\n"
        "stations:\n"
        "  # commented out on fresh install\n"
        "poll_interval: 60\n"
    )
    cfg = Config(db_path=str(tmp_path / "fresh.db"))
    assert cfg.load_from_file(str(yaml_file)) is True
    assert cfg.stations == []
    assert cfg.validate() is True
    assert (tmp_path / "fresh.db").exists()


def test_delete_station_cascades_alerts_and_atomic_set_settings(tmp_path):
    db = ConfigDatabase(str(tmp_path / "cascade.db"))
    assert db.connect() is True
    assert db.add_station(350, ["P98"], "NSW", 0.0) is True
    assert db.add_alert(350, "P98", 5.0) is True
    assert len(db.get_alerts()) == 1

    assert db.delete_station(350) is True
    assert db.get_stations() == []
    assert db.get_alerts() == []

    assert db.set_settings({"poll_interval": "30", "timezone": "Australia/Sydney"}) is True
    assert db.get_setting("poll_interval") == "30"
    assert db.get_setting("timezone") == "Australia/Sydney"
    db.close()


def test_security_validators_block_cli_flags_metadata_and_xss():
    from app.security import (
        get_expected_webauthn_origin,
        is_valid_http_url,
        is_valid_mqtt_broker,
        sanitize_webauthn_transports,
    )

    # Leading hyphens rejected for Flux/CLI safety
    assert is_safe_influx_identifier("--help") is False
    assert is_safe_influx_identifier("-t") is False
    assert is_safe_influx_identifier("fuel_prices-1") is True

    # Link-local metadata IPs blocked for HTTP & MQTT
    assert is_valid_http_url("http://169.254.169.254/latest/meta-data") is False
    assert is_valid_http_url("http://influxdb:8086") is True
    assert is_valid_mqtt_broker("169.254.169.254") is False
    assert is_valid_mqtt_broker("bad host name") is False
    assert is_valid_mqtt_broker("-flag") is False
    assert is_valid_mqtt_broker("192.168.1.100") is True
    assert is_valid_mqtt_broker("mqtt.local") is True

    # WebAuthn origin must match RP ID or subdomain
    assert get_expected_webauthn_origin("https://fuel.example.com/", "example.com") == "https://fuel.example.com"
    assert get_expected_webauthn_origin("https://evil.com/", "example.com") is None
    assert get_expected_webauthn_origin("https://notexample.com/", "example.com") is None

    # WebAuthn transports allowlist strips XSS payloads
    assert sanitize_webauthn_transports(["internal", "<img src=x onerror=alert(1)>", "usb"]) == [
        "internal",
        "usb",
    ]


def test_influx_reader_groups_rebrands_filters_ids_and_downsamples():
    reader = InfluxDBReader()
    mock_client = MagicMock()
    mock_query_api = MagicMock()
    mock_query_api.query.return_value = []
    mock_client.query_api.return_value = mock_query_api
    reader._client = mock_client
    reader._sig = ("http://localhost:8086", "tok", "org")

    reader.get_current_and_recent_prices(
        "http://localhost:8086",
        "tok",
        "org",
        "fuel_prices",
        stations_list=[{"station_id": 350, "au_state": "NSW", "discount": 0.0}],
    )
    current_flux = mock_query_api.query.call_args[0][0]
    assert 'group(columns: ["station_id", "fuel_type"])' in current_flux
    assert 'r.station_id == "350"' in current_flux
    assert 'r.station_id == "0"' in current_flux
    assert "limit(n: 5)" in current_flux

    # >30d with fuel_type filter still downsamples when station_id is None
    reader.get_price_history("http://localhost:8086", "tok", "org", "fuel_prices", days=90, fuel_type="P98")
    hist_flux = mock_query_api.query.call_args[0][0]
    assert "aggregateWindow(every: 6h, fn: mean, createEmpty: false)" in hist_flux

    # >60d single-station query uses 1h downsampling
    reader.get_price_history("http://localhost:8086", "tok", "org", "fuel_prices", days=90, station_id=350, fuel_type="P98")
    single_flux = mock_query_api.query.call_args[0][0]
    assert "aggregateWindow(every: 1h, fn: mean, createEmpty: false)" in single_flux


def test_fuelapp_write_failure_retains_cache_and_triggers_discord_alert(tmp_path):
    cfg = Config(db_path=str(tmp_path / "retry.db"))
    cfg.data_dir = str(tmp_path)
    cfg.discord_webhook_url = "https://discord.com/api/webhooks/123456/token"
    cfg.discord_price_threshold = 5.0
    cfg.save_to_database()
    cfg.db.add_station(100, ["P98"], "NSW", 0.0)
    cfg.load_from_database()

    with patch("app.main.MQTTClient") as mock_mqtt_cls:
        mock_mqtt_cls.return_value = MagicMock(connected=False)
        app = FuelApp(cfg)
        app.connected = True
        app.writer = MagicMock()
        app.writer.write_fuel_prices.return_value = False  # Simulate transient InfluxDB failure
        app.notifications = MagicMock()
        app.notifications.webhook_url = cfg.discord_webhook_url

        app.last_prices = {(100, "P98"): 200.0}
        station_obj = SimpleNamespace(code=100, name="BP Test", address="1 Rd", brand="BP", au_state="NSW")
        price_obj = SimpleNamespace(station_code=100, fuel_type="P98", price=210.0, last_updated=None)
        app.fetcher = MagicMock()
        app.fetcher.fetch_station_price_data.return_value = StationPriceData(
            stations={100: station_obj},
            prices={(100, "P98"): price_obj},
        )

        app.fetch_and_store()
        # Cache must NOT advance when InfluxDB write failed
        assert app.last_prices[(100, "P98")] == 200.0
        # Discord alert still triggered for +10c increase (>= 5c global threshold)
        app.notifications.send_notification.assert_called_once()


def test_tas_lookup_cache_fetches_second_tas_station(web_client):
    client, _ = web_client
    _create_and_login(client)

    tas_1 = SimpleNamespace(code=1001, name="TAS One", au_state="TAS")
    tas_2 = SimpleNamespace(code=1002, name="TAS Two", au_state="TAS")
    p1 = SimpleNamespace(station_code=1001, fuel_type="U91", price=190.0)
    p2 = SimpleNamespace(station_code=1002, fuel_type="P98", price=210.0)

    first_res = StationPriceData(stations={1001: tas_1, 1002: tas_2}, prices={(1001, "U91"): p1})
    second_res = StationPriceData(stations={1001: tas_1, 1002: tas_2}, prices={(1002, "P98"): p2})

    with patch.object(web_module.fetcher, "fetch_station_price_data", side_effect=[first_res, second_res]) as mock_fetch:
        r1 = client.get("/api/stations/lookup?station_id=1001")
        assert r1.status_code == 200
        assert r1.get_json()["available_fuel_types"] == ["U91"]

        # Second TAS station was in stations map from ref data, but had no cached prices -> must fetch
        r2 = client.get("/api/stations/lookup?station_id=1002")
        assert r2.status_code == 200
        assert r2.get_json()["available_fuel_types"] == ["P98"]
        assert mock_fetch.call_count == 2


def test_logout_post_only_and_password_change_rotates_session_token(web_client):
    client, cfg = web_client
    _create_and_login(client)

    # GET /logout must be rejected (prevents logout CSRF)
    assert client.get("/logout").status_code == 405

    user_before = cfg.db.get_user_by_username("admin")
    old_token = user_before["session_token"]
    assert old_token

    # Password update rotates session_token and keeps current client logged in
    r = client.put("/api/config/password", json={"current_password": "strongpassword", "new_password": "newstrongpassword2"})
    assert r.status_code == 200
    user_after = cfg.db.get_user_by_username("admin")
    assert user_after["session_token"] != old_token

    # Old composite ID is rejected by load_user
    assert web_module.load_user(f"{user_before['id']}:{old_token}") is None
    assert web_module.load_user(f"{user_after['id']}:{user_after['session_token']}") is not None

    # POST /logout succeeds
    assert client.post("/logout").status_code == 302


def test_webauthn_credentials_filters_xss_transports_and_restore_blocks_symlinks_and_zipbomb(web_client, monkeypatch):
    client, cfg = web_client
    _create_and_login(client)

    # Insert a malicious transport payload directly into SQLite to verify read-side defense-in-depth
    user = cfg.db.get_user_by_username("admin")
    cfg.db.add_credential(user["id"], b"\x01\x02", b"pk", 1, '["usb", "<img src=x onerror=alert(1)>"]')
    r = client.get("/api/webauthn/credentials")
    assert r.status_code == 200
    assert r.get_json()["credentials"][0]["transports"] == ["usb"]

    # Reject symlink inside restore archive
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zi = zipfile.ZipInfo("evil_link")
        zi.create_system = 3  # Unix
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, "/etc/passwd")
    buf.seek(0)
    r = client.post("/api/restore", data={"file": (buf, "symlink.zip")}, content_type="multipart/form-data")
    assert r.status_code == 400
    assert "symlink" in r.get_json()["error"].lower()

    # Reject oversized uncompressed archive (zip bomb protection)
    monkeypatch.setattr(web_module, "_MAX_RESTORE_UNCOMPRESSED_BYTES", 1024)
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.bin", b"A" * 4096)
    bomb_buf.seek(0)
    r = client.post("/api/restore", data={"file": (bomb_buf, "bomb.zip")}, content_type="multipart/form-data")
    assert r.status_code == 400
    assert "size" in r.get_json()["error"].lower()


def test_alerts_crud_ha_card_validation_and_mqtt_ssrf(web_client):
    client, cfg = web_client
    _create_and_login(client)

    cfg.db.add_station(350, ["P98"], "NSW", 0.0, station_name="Shell Sydney")

    # Alerts CRUD
    assert client.post("/api/alerts", json={"station_id": 350, "fuel_type": "P98", "threshold": 5.0}).status_code == 201
    alerts = client.get("/api/alerts").get_json()["alerts"]
    assert len(alerts) == 1
    aid = alerts[0]["id"]
    assert client.put(f"/api/alerts/{aid}/toggle", json={"enabled": False}).status_code == 200
    assert client.get("/api/alerts").get_json()["alerts"][0]["enabled"] is False
    assert client.delete(f"/api/alerts/{aid}").status_code == 200
    assert client.get("/api/alerts").get_json()["alerts"] == []

    # HA card generator validates fuel_type
    assert client.post("/api/ha/generate-card", json={"fuel_type": "INVALID\ninjected: true"}).status_code == 400
    r_ok = client.post("/api/ha/generate-card", json={"fuel_type": "P98"})
    assert r_ok.status_code == 200
    assert "sensor.shell_sydney_p98_price" in r_ok.get_json()["yaml"]

    # MQTT test blocks link-local metadata IP
    r_ssrf = client.post("/api/config/mqtt/test", json={"mqtt_broker": "169.254.169.254", "mqtt_port": 1883})
    assert r_ssrf.status_code == 400


