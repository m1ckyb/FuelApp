"""Inspect the structure of prices returned by nsw-tas-fuel-api-client."""

import asyncio
import os

import aiohttp
from nsw_tas_fuel import NSWFuelApiClient


async def main():
    client_id = os.getenv("FUEL_API_CLIENT_ID", "")
    client_secret = os.getenv("FUEL_API_CLIENT_SECRET", "")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        client = NSWFuelApiClient(
            session=session,
            client_id=client_id,
            client_secret=client_secret,
        )
        data = await client.get_fuel_prices()
        if data.prices:
            p = data.prices[0]
            print(f"Price object keys: {dir(p)}")
            print(f"Price: {p.price}")
            if hasattr(p, "last_updated"):
                print(f"Last updated: {p.last_updated} (Type: {type(p.last_updated)})")
            else:
                print("No last_updated field found")
        else:
            print("No prices found")


if __name__ == "__main__":
    asyncio.run(main())
