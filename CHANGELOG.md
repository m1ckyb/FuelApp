# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and starting after `0.1.7` this project adheres to [Calendar Versioning (CalVer)](https://calver.org/) (`YYYY.M.MICRO`). Earlier releases (`0.0.1`–`0.1.7`) used [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2027.1.0] - 2027-01-03
### Added
- **Testing**: Expanded `tests/test_app.py` with tests covering Flux identifier validation, cross-worker config isolation, trend calculation, newly added station dashboard placeholders, history downsampling, password updates, WebAuthn error handling, `paho-mqtt` v2 callbacks, fresh-install YAML bootstrap, station-delete alert cascading, TAS lookup caching, POST-only logout + session token rotation, zip bomb/symlink blocking, and MQTT SSRF protection.
- **Database**: Added index on `login_attempts(updated_at)` to speed up stale rate-limit pruning and added rotatable `session_token` on `users`.
- **Architecture**: Extracted security/validation helpers (`app/security.py`) and Home Assistant card generation (`app/ha.py`) from `app/web.py`.

### Changed
- **Versioning**: Switched project versioning scheme from Semantic Versioning (SemVer) to Calendar Versioning (CalVer, `YYYY.M.MICRO`).
- **Architecture**: Extracted reusable worker-scoped `InfluxDBReader` and typed `CachedStation`/`CachedPrice` dataclasses into `app/data.py`, and deduplicated trend computation (`_compute_trend`) and Settings form saving (`saveConfigSection`).
- **Performance**: Added a 5-minute TTL cache to `/api/stations/lookup`, filtered InfluxDB current-price queries to active station IDs (`limit(n: 5)`), avoided redundant NSW reference-data API calls per poll, removed duplicate per-request SQLite station reads, cached user-existence checks, and extended history downsampling to filtered >30d multi-station and >60d single-station queries.
- **Frontend**: Added Subresource Integrity (SRI) hashes to CDN assets, removed broken `date-fns` CDN tag in favor of native `Intl.RelativeTimeFormat`, deduplicated Chart.js builders in `dashboard.html`, added warning toast styling, and replaced inline event handlers in `alerts.html` and `settings.html` with delegated listeners.
- **Infrastructure**: Added SHA-256 checksum verification for `influxdb2-client` in `Dockerfile` and omitted docs/dev scripts from the runtime image.
- **Dependencies**: Bumped `nsw-tas-fuel-api-client` from `0.0.1` to `0.0.2` and aligned Python requirement (`>=3.14`) across `setup.py`, CI, and documentation.
- **Dependencies**: Bumped `PyYAML` from `6.0.3` to `6.0.5` (adds Python 3.15 support and mitigates CVE-2026-142207).
- **Dependencies**: Bumped `croniter` from `7.0.0` to `8.0.1`.
- **Dependencies**: Bumped `webauthn` from `3.0.1` to `3.1.0`.
- **CI/CD**: Increased Dependabot `open-pull-requests-limit` to `10` for `pip` updates and expanded CI test matrix to Python `3.14` and `3.15`.

### Fixed
- **Reliability**: Fixed fresh-install boot crash when `stations:` in `config.yaml.docker` is empty/null, allowed the scheduler to boot idle with zero stations and retry initial InfluxDB connection, made `InfluxDBReader` thread-safe under multi-threaded Gunicorn workers, unified env-vs-SQLite config precedence, persisted config updates atomically in one transaction, cascaded alert deletion when removing stations, and added timeouts/config refresh to backup/restore CLI runs.
- **Reliability**: Fixed InfluxDB series-splitting corruption on station rebrands by grouping Flux queries by `["station_id", "fuel_type"]`, stopped advancing `FuelApp.last_prices` before InfluxDB writes succeed, reconnected `InfluxDBWriter` dynamically on DB config changes, and fixed `_lookup_cache` returning empty fuel types on a second TAS station lookup.
- **Reliability**: Fixed cross-worker configuration clobbering and partial in-memory mutation in `PUT /api/config` by refreshing from SQLite first, validating all fields before persisting, and writing only submitted keys.
- **Reliability**: Ensured newly added stations appear immediately on the Dashboard before the first scheduled poll, and refreshed DB config in `/api/prices/history`.
- **Security**: Validated `influxdb_bucket` and `influxdb_org` against Flux injection and CLI argument injection (blocking leading hyphens), disallowed runtime disabling of `auth_enabled` via API, added rate limiting to `/api/config/mqtt/test`, `/api/config/discord/test`, and `/api/config/password`, and added `Content-Security-Policy`, `Permissions-Policy`, and conditional HSTS headers.
- **Security**: Fixed stored XSS vector in WebAuthn `transports`, gated `ProxyFix` behind `REVERSE_PROXY`, validated WebAuthn origins against `webauthn_rp_id`, converted `/logout` to CSRF-protected `POST`, rotated session tokens on password change, blocked link-local metadata IPs on HTTP/MQTT endpoints, added `MAX_CONTENT_LENGTH` + zip bomb/symlink protection to `/api/restore`, enforced `0o600` creation mode on `.flask_secret`, validated `fuel_type` in HA card generation, and fixed `scripts/check_nsw_structure.py` for async API usage.

### Removed
- Removed unused `schedule` dependency from `requirements.txt` and dead imports across `app/`.

## [0.1.7] - 2026-11-21
### Added
- **Testing & CI/CD**: Added a `pytest` unit and integration test suite (`tests/test_app.py`) and wired it as a CI gate in `.github/workflows/docker-publish.yml`.
- **Observability**: Added unauthenticated `/healthz` liveness endpoint and Docker `healthcheck` for the `fuelapp` service in `docker-compose.yml`.
- **Database**: Cached `station_name` and `station_address` in SQLite `stations` table and added indexes for `webauthn_credentials(user_id)` and `price_alerts(station_id)`.

### Changed
- **Architecture**: Decoupled `/api/stations`, `/api/alerts`, and `/api/ha/generate-card` from blocking live NSW/TAS API calls by reading cached station metadata from SQLite.
- **Architecture**: Consolidated `/api/prices/current` into a single InfluxDB query using context managers (`with InfluxDBClient(...)`) and added 6-hour downsampling for broad >30d history queries.
- **MQTT**: Migrated `paho-mqtt` client to v2 `CallbackAPIVersion.VERSION2` with randomized client IDs and live reconnection on config changes.
- **Frontend**: Consolidated shared JS utilities (`escapeHtml`, `safeParseJSON`, WebAuthn Base64URL helpers) into `templates/base.html` and deduplicated station lookup logic.
- **Infrastructure**: Parameterized default credentials in `docker-compose.yml` via `.env` variables and bound InfluxDB port to `127.0.0.1:8086`.
- **Dependencies**: Bumped `python` base image from `3.14-alpine` to `3.15-alpine` in Dockerfile.
- **Dependencies**: Bumped `gunicorn` from `26.0.0` to `27.0.1`.
- **Dependencies**: Bumped `croniter` from `6.2.4` to `7.0.0`.
- **Dependencies**: Bumped `paho-mqtt` from `2.1.0` to `2.2.0`.
- **Dependencies**: Bumped `aiohttp` from `3.14.3` to `3.14.5`.
- **Dependencies**: Bumped `webauthn` from `3.0.0` to `3.0.1`.
- **Dependencies**: Bumped `python-dotenv` from `1.2.2` to `1.2.4`.

### Fixed
- **Reliability**: Fixed guaranteed `AttributeError` crash on shutdown and `--once` runs by implementing `InfluxDBWriter.close()`.
- **Reliability**: Fixed per-request SQLite connection leak and repeated schema DDL in `Config.load_from_database()` by reusing the initialized `ConfigDatabase` instance.
- **Reliability**: Fixed multi-worker state desynchronization in `update_station()` that returned spurious 404s across Gunicorn workers.
- **Reliability**: Fixed scheduler loop so changes to `cron_schedule`, `poll_interval`, `timezone`, and MQTT settings apply dynamically without container restarts.
- **Reliability**: Added a 10-second `aiohttp.ClientTimeout` to `DiscordClient` and filtered out removed fuel types from global average price calculations.
- **Security**: Fixed path traversal / Zip Slip prefix check in backup download and restore using `Path.is_relative_to()`, isolated restore extraction in `tempfile.TemporaryDirectory`, pruned old backup archives, and removed raw stderr/exception leaks.
- **Security**: Added SSRF validation for Discord webhook URLs and InfluxDB URLs, strict validation for cron/timezone/station/alert inputs, atomic `BEGIN IMMEDIATE` rate limiting and first-user setup, WebAuthn login rate limiting + `session.clear()`, and `PRAGMA foreign_keys=ON`.
- **Security**: Fixed XSS vectors across `dashboard.html`, `settings.html`, `stations.html`, and `alerts.html` by escaping all dynamic values and replacing inline `onclick` string interpolation with delegated `data-*` listeners.
- **Frontend**: Fixed event listener leak on Dashboard refresh and preserved Average Prices trend arrows when changing grouping or sorting.

### Removed
- Removed dead code (`save_config()`, unused `DATA_NSW_FUEL_STATION`, redundant `webauthn` import, unused `safe_url`, unused `schedule` import).

## [0.1.6] - 2026-08-15
### Added
- Dashboard: Added an "Average Prices" section at the top of the dashboard that calculates and displays the average price across all monitored stations for each fuel type.
- Dashboard: Average prices are now fully interactive, allowing you to click on them to view historical trends and see price direction indicators (up/down arrows).
- Integrations: Average prices are now published to Home Assistant via MQTT (`sensor.average_prices_*_price`).
- Integrations: Added an "Average" option to the Home Assistant Card Generator to generate a card for average prices.

### Fixed
- Integrations: Fixed an issue where Average Prices were not formatted to 1 decimal place in Home Assistant.
- Integrations: Fixed an issue where Average Prices for some fuel types would show as 'Unknown' in Home Assistant if the fuel type lacked an immediate price update, by ensuring all configured fuel types are correctly discovered.

## [0.1.5] - 2026-07-28
### Added
- **Security**: Added anti-CSRF protection across all forms and AJAX endpoints utilizing `Flask-WTF`.
- **Database**: Implemented an SQLite-backed rate limiter to persist and synchronize rate limit checks across multiple Gunicorn workers.

### Fixed
- **Security**: Fixed Flask Session Secret desynchronization bug under Gunicorn concurrency by introducing file-locking logic.
- **Reliability**: Added connection and socket timeout constraints to outbound aiohttp requests.
- **Reliability**: Implemented lazy thread-local connection pools in `ConfigDatabase` to prevent database access thread locks.
- **Scalability**: Decoupled dashboard price querying from the live NSW/TAS APIs by reading cached price indices from InfluxDB.
- **Architecture**: Enforced database lookup reload states to keep configuration unified across different Gunicorn worker instances.
- **Infrastructure**: Configured default CPU and memory limits inside `docker-compose.yml`.

## [0.1.4] - 2026-06-27
### Added
- **CI/CD**: Added Dependabot configuration to automatically update dependencies for Python (`pip`), Docker, and GitHub Actions.
- **Security**: Added rate limiting on login, setup, and WebAuthn endpoints to mitigate brute-force attacks (`app/web.py`).
- **Security**: Added security hardening headers (`X-Content-Type-Options`, `X-Frame-Options`, `X-XSS-Protection`) to all HTTP responses (`app/web.py`).
- **Security**: Added password strength enforcement requiring a minimum of 8 characters for new passwords (`app/web.py`).
- **Security**: Enabled `SESSION_COOKIE_HTTPONLY` and conditional `SESSION_COOKIE_SECURE` behind `FORCE_HTTPS`/`REVERSE_PROXY` env vars (`app/web.py`).
- **Security**: Dockerfile now runs the application as a non-root `fuelapp` user (`Dockerfile`).

### Changed
- **Security**: Updated `aiohttp` to `3.14.0` in `requirements.txt` to mitigate known CVEs (CVE-2026-34993, CVE-2026-47265).
- **Security**: Hardened Flask session cookies by setting `SESSION_COOKIE_SAMESITE = 'Strict'` for better CSRF protection.
- **Security**: Switched InfluxDB backup/restore from CLI `--token` argument to `INFLUX_TOKEN` environment variable to prevent secret leakage via process listings (`app/web.py`).
- **Security**: Validated `station_id` query parameter in the price history API to prevent Flux query injection (`app/web.py`).
- **Security**: Restrictive file permissions (`0o600`) set on SQLite database and Flask secret key files (`app/config.py`, `app/web.py`).
- **Security**: Improved backup filename validation using `Path.resolve()` to prevent directory traversal (`app/web.py`).
- **Security**: Session is now cleared before login to prevent session fixation attacks (`app/web.py`).
- **Security**: Removed application version number from `/api/config` response to reduce information disclosure (`app/web.py`).
- **Security**: Removed internal exception details from API error responses (`app/web.py`).
- **Database**: Enabled SQLite WAL journal mode and 5-second busy timeout for better concurrent access across Gunicorn workers (`app/config.py`).
- **Configuration**: Kept default Docker Compose environment using `my-super-secret-auth-token` as the InfluxDB authentication token to align with restored database snapshot parameters.
- **API**: Added `Cache-Control` headers to prevent browser-side caching of `/api/` endpoints, ensuring users always see live data when loading or refreshing the dashboard.

### Fixed
- **Security**: Fixed a "Zip Slip" directory traversal vulnerability in the backup restore functionality (`app/web.py`) by explicitly validating paths of files within user-uploaded archives.
- **Database**: Fixed a bug in background scheduler where new stations or fresh database environments did not write baseline prices to InfluxDB due to skipping writes when no previous price exists.

## [0.1.3] - 2026-05-20
### Changed
- Reorganized the Settings page layout: Moved Discord and InfluxDB configuration to the second column for better balance.

## [0.1.2] - 2026-05-20
### Added
- **Fuel Discounts**: Ability to configure individual station fuel discounts (in cents). Discounts are applied to raw API prices before storage in InfluxDB, publication to MQTT, or display on the dashboard.

### Changed
- Pinned all dependencies in `requirements.txt` to specific versions for better reproducibility.
- Updated `README.md` and `GEMINI.md` to accurately reflect current features and project structure.

## [0.1.1] - 2026-05-04
### Added
- Implemented a robust authentication system supporting traditional Username/Password and modern Passkeys (WebAuthn).
- Added a first-run setup flow for initial administrator account creation.
- Added Passkey management in settings, including support for wildcard subdomains by configuring the Relying Party ID.
- Added an Account Security section in settings for password updates and WebAuthn credential management.
- Added support for "Remember Me" sessions to maintain user login across browser restarts.
- Integrated WebAuthn "discoverable credentials" (resident keys) allowing users to log in with a passkey without entering a username.
- Added a user dropdown menu to the navigation bar for easy access to security settings and logout.
- Added `ProxyFix` middleware support for better compatibility with reverse proxies (Cloudflare, Nginx).
- Implemented a global 500 error handler that returns JSON for API requests.
- Added enhanced frontend diagnostic logging to catch and report non-JSON responses from proxies.

### Changed
- All web interface and API routes are now protected by authentication.
- Updated `requirements.txt` with `Flask-Login` and `webauthn` dependencies.
- Updated database schema to store users and WebAuthn credentials securely.
- Updated navigation bar to conditionally display user-specific options.
- Hardened all API endpoints with consistent `@login_required` decorators.
- Improved API authentication to return `401 Unauthorized` JSON instead of HTML redirects for better frontend compatibility.
- Improved backup download reliability through reverse proxies by utilizing a two-step Create (POST) and Download (GET) workflow.

### Fixed
- Resolved security vulnerability where the web interface and API were accessible without authentication.
- Fixed `AttributeError` during Passkey registration and login caused by library version mismatches.
- Fixed logic bug in backup download frontend that caused "Invalid response" errors on successful downloads.
- Resolved Passkey "Origin Mismatch" errors by correctly configuring the Relying Party ID for the target domain.

## [0.1.0] - 2026-05-04
### Added
- Multi-state support: Added ability to monitor fuel stations in both New South Wales (NSW) and Tasmania (TAS).
- Station State Configuration: Added `au_state` field to station settings in the Web UI and database.
- Settings: Displayed application version number (from VERSION.txt) in the System Information section.
- Price Alerts: Added ability to monitor specific stations and fuel types for price increases.
- Discord Notifications: Added integration to send notifications via Discord webhooks when price increases exceed a configured threshold.
- Added 'Test Notification' button to Discord settings to verify webhook connectivity.
- Improved security by masking sensitive fields like Discord Webhook URL and API secrets in the Web UI.
- New 'Alerts' management page in the Web UI to configure granular price thresholds.

### Changed
- Switched fuel API client from `nsw-fuel-api-client` to `nsw-tas-fuel-api-client`.
- Updated configuration and Web UI to support NSW/TAS Fuel API OAuth credentials (`client_id` and `client_secret`).
- Refactored fuel data fetching to support the asynchronous API of the new client library and parallel fetching across multiple states.
- MQTT: Updated Home Assistant discovery to correctly identify the manufacturer (NSW or TAS FuelCheck) based on the station's state.
- Discord Alerts: Refined notification logic to allow disabling global alerts by setting the threshold to 0, while still allowing specific alerts to trigger.

### Fixed
- Fixed stale data issue in Gunicorn environment by ensuring 'get_stations' and 'get_current_prices' API endpoints fetch configuration directly from the database instead of relying on per-worker in-memory cache.

## [0.0.5] - 2026-03-17
### Added
- Dashboard: Added sorting and grouping options. Users can now group prices by Station or Fuel Type and sort by Name or Price.
- Web App: Added timezone support for the web process, ensuring logs and timestamps match the configured timezone.
- HA Generator: Improved Home Assistant Card Generator with a cleaner modal-based interface and added 'PDL' fuel type support.
- Dashboard: Improved 'Last Updated' display with real-time relative time (e.g., "5 minutes ago") when the date-fns library is available.
- UI: Refined dashboard aesthetics by reducing padding and font sizes on price cards for better information density.

### Changed
- Dashboard: UI now fetches and displays a "Fetched At" timestamp from the API to confirm when the last check occurred.
- Logging: Enhanced backend logging for the HA card generation process to aid in troubleshooting.

## [0.0.4] - 2026-01-02
### Fixed
- Settings: Added missing "PDL" fuel type to the dropdown in the Home Assistant Card Generator.

## [0.0.3] - 2026-01-02
### Added
- MQTT: Added 'Test Connection' button to MQTT settings to verify broker connectivity.
- Settings: Added 'Home Assistant Card Generator' to settings, allowing users to generate Lovelace YAML for ranked fuel price cards based on their configured stations.
- Scripts: Added 'deduplicate_db.py' script to remove redundant historical data from InfluxDB while preserving price change history.
- Dashboard: Added "Last Updated" timestamp next to the Refresh button to show when prices were last fetched.

### Changed
- Dashboard: Reverted caching implementation. The Dashboard now fetches fresh data from the NSW FuelCheck API on every load/refresh to ensure real-time accuracy.
- Dashboard: Updated price card grid to be dynamic (flex-based), allowing up to 5 cards per row and expanding to fill available space.
- UI: Made price cards slimmer with reduced padding and font sizes for better information density.
- UI: Moved Home Assistant Card Generator to a dedicated modal with a cleaner interface, accessible from the "Home Assistant (MQTT)" card header.
- UI: Improved layout of settings buttons to prevent visual overcrowding.
- Backend: Optimized InfluxDB storage to only write data points when fuel prices actually change, significantly reducing database growth for stable prices.
- UI: Reorganized Settings page layout into two balanced columns for better usability and reduced scrolling.
- UI: Changed default fuel type selection in Price Trends chart to 'P98' (or first available) instead of 'All Fuel Types' to reduce visual clutter.

### Fixed
- Web App: Fixed timezone issue where the web interface (and logs) used UTC instead of the configured timezone (e.g., Australia/Sydney).
- HA Generator: Fixed "Generate YAML" button responsiveness by improving error handling and fixing a broken JavaScript selector that prevented the button from working in some browsers.
- Dashboard: Fixed price trend calculation to correctly show up/down arrows even when the current price has already been written to InfluxDB.
- Dashboard: Improved 'Last Updated' display in dashboard to handle missing date libraries gracefully and ensure the time is always shown.
- Dashboard: Fixed layout shift in Price Trends chart by enforcing a minimum height for the chart container.
- Dashboard: Fixed page scroll jumping to top when clicking on a Station Name to view price history.
- Settings: Fixed MQTT settings issue where saving with a blank password would clear the existing password.
- Settings: Fixed MQTT "Test Connection" functionality to correctly use the stored password when the password field is left blank.
- Settings: Fixed "Copy to Clipboard" functionality in Settings page to work in non-secure (HTTP) contexts by adding a fallback mechanism.

## [0.0.2] - 2026-01-01
### Added
- Added Home Assistant MQTT Integration:
    - New MQTT configuration section in Settings.
    - Automatic discovery of fuel stations as Home Assistant devices/sensors.
    - Real-time price updates pushed to Home Assistant via MQTT.
- Added ability to lookup and pre-select available fuel types when adding or editing a station.
- Added a station-wide price history modal, accessible by clicking the station name on the Dashboard, displaying trends for all monitored fuel types at once.
- Added automated security scanning (Bandit and pip-audit) with reports stored in the `SECURITY/` directory.
- Added `DATA_DIR` environment variable support for persistent storage.
- Moved `config.db` and `.flask_secret` to the configured data directory (defaults to `/app/config` in Docker).
- Persistent volume support in `docker-compose.yml`.
- Added Backup & Restore functionality for InfluxDB data in the Settings page.
- Added `/api/backup` and `/api/restore` endpoints to the web API.
- Added `influxdb2-cli` to the Docker image to support backup operations.
- Added station name display to the Stations management page.
- Redesigned the Web UI with a modern dark theme inspired by RouteGhost.
- Implemented Gunicorn as the WSGI server for improved performance and reliability.
- Added Cron scheduling support (`cron_schedule`) for precise task timing.
- Added Timezone support (`timezone`) ensuring accurate scheduling (defaults to Australia/Sydney).
- Added `croniter` and `tzdata` dependencies.

### Changed
- Updated price cards on the Dashboard to use visual indicators for price trends:
    - Red up-triangle for price rise.
    - Green down-triangle for price drop.
    - Grey dash for stable price.
- Updated `dashboard.html` to allow viewing price trends without selecting a specific station or fuel type.
- Updated `web_app.py` logic for price history API to handle optional filters.
- Unified the page layout and container widths across the entire application.
- Updated the Stations table header from "Station ID" to "Station".
- Improved `.gitignore` to exclude local `data/` directory and keep the repository clean.
- Refactored codebase structure:
    - Moved source code to `app/` package.
    - Merged configuration files into `app/config.py`.
    - Merged data handling files into `app/data.py`.
    - Moved scripts to `scripts/` directory.
    - Added `run.py` as the application entry point.
- Integrated application logging with Gunicorn output.
- Migrated to a single-container architecture using Supervisor to run both Gunicorn (Web) and the Scheduler (Worker).
- Switched Docker base image to `python:3.12-alpine` with multi-stage build, reducing image size by >50%.

### Fixed
- Fixed form label visibility in Settings when editing options by ensuring they use the correct theme color.
- Fixed an issue where station updates might not appear immediately due to caching across Gunicorn workers by ensuring the API always reads the latest configuration from the database.
- Fixed an issue where price trends chart would not load initially.
- Fixed the "Edit" button functionality on the Stations management page.
- Unified `card-header` background colors across all pages for a consistent theme.
- Fixed missing background polling in Docker by ensuring the scheduler runs alongside the web server.

### Removed
- Removed default stations (350 and 4711) from configuration files and the database.

## [0.0.1] - 2025-12-31
### Added
- Initial setup of NSW Fuel Station Price Monitor.
- Real-time fuel price fetching from NSW FuelCheck API.
- InfluxDB integration for historical data storage.
- Modern Web UI for visualization and management.
- Docker support with docker-compose.
