"""Home Assistant Lovelace card generation utilities."""

from __future__ import annotations

import re
from typing import Any, Optional

from .config import ALLOWED_FUEL_TYPES


def ha_slugify(text: str) -> str:
    """Slugify a string for Home Assistant entity IDs (lowercase, underscores)."""
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s_]", "", text)
    text = re.sub(r"\s+", "_", text)
    return text


def generate_ha_card_yaml(
    fuel_type: str,
    stations_list: list[dict[str, Any]],
) -> tuple[Optional[str], Optional[str], int]:
    """Generate Home Assistant Lovelace YAML for a fuel type or 'Average'.

    Returns:
        Tuple of (yaml_content, error_message, http_status).
    """
    if fuel_type != "Average" and fuel_type not in ALLOWED_FUEL_TYPES:
        return None, f"Invalid fuel type: {fuel_type}", 400

    if fuel_type == "Average":
        yaml_content = """type: custom:vertical-stack-in-card
cards:
  - type: custom:mushroom-title-card
    title: 📊 Average Fuel Prices
    alignment: center
    card_mod:
      style: |
        ha-card {
          font-size: 18px;
          font-weight: bold;
        }
  - type: custom:auto-entities
    card:
      type: grid
      columns: 2
      square: false
    card_param: cards
    sort:
      method: name
    filter:
      include:
        - entity_id: sensor.average_prices_*_price
          options:
            type: custom:mushroom-entity-card
            icon: mdi:gas-station
            icon_color: blue
    exclude: []
    show_empty: true"""
        return yaml_content, None, 200

    entities = []
    fuel_slug = ha_slugify(fuel_type)
    for station in stations_list:
        if fuel_type in station.get("fuel_types", []):
            sid = station["station_id"]
            name = station.get("station_name") or f"Station {sid}"
            device_slug = ha_slugify(name)
            entities.append(f"sensor.{device_slug}_{fuel_slug}_price")

    if not entities:
        return None, f"No stations found with fuel type {fuel_type}", 404

    prices_list_str = ",\n                ".join(
        [f"states('{e}') | float(0)" for e in entities]
    )

    yaml_content = f"""type: custom:vertical-stack-in-card
cards:
  - type: custom:mushroom-title-card
    title: ⛽ {fuel_type} Fuel Prices
    alignment: center
    card_mod:
      style: |
        ha-card {{
          font-size: 18px;
          font-weight: bold;
        }}
  - type: custom:auto-entities
    card:
      type: grid
      columns: 1
      square: false
    card_param: cards
    sort:
      method: state
      numeric: true
      reverse: false
    filter:
      include:
        - entity_id: sensor.*_{fuel_slug}_price
          options:
            type: custom:mushroom-template-card
            icon: mdi:fuel
            primary: >-
              {{% set name = state_attr(entity, 'friendly_name') %}} {{% if name is
              not none %}}
                {{{{ name | replace(' {fuel_type} Price', '') }}}}
              {{% else %}}
                {{{{ entity }}}}
              {{% endif %}}
            secondary: "{{{{ states(entity) }}}} ¢/L"
            icon_color: |
              {{% set prices = [
                {prices_list_str}
              ] | select('>', 0) | list | sort %}}
              {{% set value = states(entity) | float(0) %}}
              {{% if prices | length > 0 and value > 0 %}}
                {{% if value == prices[0] %}} green
                {{% elif prices | length > 1 and value == prices[1] %}} darkgreen
                {{% elif value == prices[-1] %}} red
                {{% elif prices | length > 1 and value == prices[-2] %}} lightcoral
                {{% else %}} orange
                {{% endif %}}
              {{% else %}}
                grey
              {{% endif %}}
    exclude: []
    show_empty: true"""
    return yaml_content, None, 200
