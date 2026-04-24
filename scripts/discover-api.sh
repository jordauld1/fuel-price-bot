#!/usr/bin/env bash
# Discover QLD Fuel Price API structure - run this after getting your subscriber token
# Usage: FPQ_SUBSCRIBER_TOKEN=your-token ./scripts/discover-api.sh

set -euo pipefail

if [[ -z "${FPQ_SUBSCRIBER_TOKEN:-}" ]]; then
  if [[ -f .env ]]; then
    export $(grep -v '^#' .env | xargs)
  fi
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

echo "--- Geographic Regions ---"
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

echo "--- Sample Site Details (first region, limited) ---"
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

echo "--- Sample Prices (first region, limited) ---"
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
echo "Use the output above to verify/adjust:"
echo "  1. The correct geoRegionId for Brisbane"
echo "  2. Brand names for major retailers"
echo "  3. Fuel type names matching your preferences"
echo "  4. Field names in the Code node if they differ"
echo "============================================"
