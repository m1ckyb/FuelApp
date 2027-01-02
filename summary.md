# NSW & TAS Fuel Station Price Monitor - Feature Summary

## Core Features
- **Multi-State Real-time Monitoring**: Fetches fuel prices from NSW and TAS FuelCheck APIs on configurable interval or cron schedules.
- **Data Persistence**: Stores price history in InfluxDB 2.x for trend analysis and SQLite (WAL mode) for configuration, stations, alerts, and users.
- **Web Dashboard**: Dark-themed, responsive UI showing current prices, averages, discounts, and trend indicators (Rise/Drop/Stable).
- **Station & Alert Management**: Lookup, add, edit, and remove stations/fuel types and configure Discord price-increase alerts via UI.
- **Authentication & Security**: Password and Passkey (WebAuthn) authentication, CSRF protection, rate limiting, and session token rotation.
- **Home Assistant Integration**: MQTT auto-discovery, live price publishing, and Lovelace card YAML generator.
- **Historical Analysis**: Interactive charts for 1/7/14/28/30/90 day price history with automatic downsampling.
- **Backup & Restore**: Built-in tools to backup and restore InfluxDB data.

## Technical Stack
- **Language**: Python 3.14 / 3.15
- **Web Framework**: Flask with Gunicorn
- **Database**: InfluxDB 2.7 (TimeSeries), SQLite (Configuration)
- **Frontend**: Bootstrap 5, Chart.js
- **Deployment**: Docker Compose with Supervisor
