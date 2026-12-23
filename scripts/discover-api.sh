#!/usr/bin/env bash
# Show the regions, brands, fuel types and data format of the Queensland fuel price API.
# Run it from the repo folder once your token is in .env, or give the token directly:
# FPQ_SUBSCRIBER_TOKEN=your-token ./scripts/discover-api.sh

set -euo pipefail

# Only the token: nothing else in .env is needed here.
if [[ -z "${FPQ_SUBSCRIBER_TOKEN:-}" && -f .env ]]; then
  FPQ_SUBSCRIBER_TOKEN=$(sed -n 's/^FPQ_SUBSCRIBER_TOKEN=//p' .env | tail -n 1 | tr -d "\r\"' ")
fi

if [[ -z "${FPQ_SUBSCRIBER_TOKEN:-}" ]]; then
  echo "ERROR: Set FPQ_SUBSCRIBER_TOKEN in .env or as environment variable"
  exit 1
fi

API_BASE="https://fppdirectapi-prod.fuelpricesqld.com.au"
AUTH_HEADER="FPDAPI SubscriberToken=${FPQ_SUBSCRIBER_TOKEN}"

echo "============================================"
echo "QLD Fuel Price API Discovery"
echo "============================================"
echo ""

# GeoRegionLevel 1 = suburb, 2 = city or council area, 3 = state
echo "--- Geographic Regions (all of Australia, so it's long) ---"
curl -s -H "Authorization: ${AUTH_HEADER}" \
  -H "Content-Type: application/json" \
  "${API_BASE}/Subscriber/GetCountryGeographicRegions?countryId=21" | python3 -m json.tool
echo ""

echo "--- Fuel Brands ---"
curl -s -H "Authorization: ${AUTH_HEADER}" \
  -H "Content-Type: application/json" \
  "${API_BASE}/Subscriber/GetCountryBrands?countryId=21" | python3 -m json.tool
echo ""

echo "--- Fuel Types ---"
curl -s -H "Authorization: ${AUTH_HEADER}" \
  -H "Content-Type: application/json" \
  "${API_BASE}/Subscriber/GetCountryFuelTypes?countryId=21" | python3 -m json.tool
echo ""

echo "--- Sample Site Details (from all of Queensland: level 3, id 1) ---"
curl -s -H "Authorization: ${AUTH_HEADER}" \
  -H "Content-Type: application/json" \
  "${API_BASE}/Subscriber/GetFullSiteDetails?countryId=21&geoRegionLevel=3&geoRegionId=1" | python3 -c "
import json, sys
data = json.load(sys.stdin)
print('Response keys:', list(data.keys()) if isinstance(data, dict) else f'Array of {len(data)} items')
if isinstance(data, dict):
    for key, value in data.items():
        if isinstance(value, list) and len(value) > 0:
            print(f'  {key}: array of {len(value)} items')
            print(f'  First item keys: {list(value[0].keys()) if isinstance(value[0], dict) else type(value[0])}')
            print(f'  First item sample: {json.dumps(value[0], indent=2)[:500]}')
elif isinstance(data, list) and len(data) > 0:
    print(f'First item keys: {list(data[0].keys()) if isinstance(data[0], dict) else type(data[0])}')
    print(f'First item sample: {json.dumps(data[0], indent=2)[:500]}')
"
echo ""

echo "--- Sample Prices (from all of Queensland: level 3, id 1) ---"
curl -s -H "Authorization: ${AUTH_HEADER}" \
  -H "Content-Type: application/json" \
  "${API_BASE}/Price/GetSitesPrices?countryId=21&geoRegionLevel=3&geoRegionId=1" | python3 -c "
import json, sys
data = json.load(sys.stdin)
print('Response keys:', list(data.keys()) if isinstance(data, dict) else f'Array of {len(data)} items')
if isinstance(data, dict):
    for key, value in data.items():
        if isinstance(value, list) and len(value) > 0:
            print(f'  {key}: array of {len(value)} items')
            print(f'  First item keys: {list(value[0].keys()) if isinstance(value[0], dict) else type(value[0])}')
            print(f'  First item sample: {json.dumps(value[0], indent=2)[:500]}')
elif isinstance(data, list) and len(data) > 0:
    print(f'First item keys: {list(data[0].keys()) if isinstance(data[0], dict) else type(data[0])}')
    print(f'First item sample: {json.dumps(data[0], indent=2)[:500]}')
"
echo ""
echo "============================================"
echo "For another default region, find its GeoRegionId above (GeoRegionLevel 2)"
echo "and set FPQ_GEO_REGION_ID and FPQ_DEFAULT_REGION_NAME in .env."
echo "============================================"
