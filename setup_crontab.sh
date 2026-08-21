#!/bin/bash
# setup_crontab.sh — Lägg till automatisk hämtning av spotpriser och väder
# Kör: bash setup_crontab.sh

# Spara befintlig crontab
crontab -l > /tmp/crontab_backup_$(date +%Y%m%d_%H%M%S) 2>/dev/null
echo "Backup av befintlig crontab sparad i /tmp/"

# Kolla om redan installerad
if crontab -l 2>/dev/null | grep -q "spotpris"; then
    echo "SKIP: Spotpris-crontab finns redan"
    SKIP_SPOT=1
else
    SKIP_SPOT=0
fi

if crontab -l 2>/dev/null | grep -q "vader.log"; then
    echo "SKIP: Väder-crontab finns redan"
    SKIP_WEATHER=1
else
    SKIP_WEATHER=0
fi

if [ "$SKIP_SPOT" = "1" ] && [ "$SKIP_WEATHER" = "1" ]; then
    echo "Allt redan installerat."
    exit 0
fi

# Hämta befintlig crontab + lägg till nya rader
(crontab -l 2>/dev/null; echo ""; echo "# ── Spotpriser dagligen kl 14:15-14:18 (alla zoner) ──"
[ "$SKIP_SPOT" = "0" ] && cat << 'SPOT'
15 14 * * * curl -s -X POST http://localhost:5000/api/prices/fetch -H "Content-Type: application/json" -d '{"area":"SE1"}' >> /tmp/spotpris.log 2>&1
16 14 * * * curl -s -X POST http://localhost:5000/api/prices/fetch -H "Content-Type: application/json" -d '{"area":"SE2"}' >> /tmp/spotpris.log 2>&1
17 14 * * * curl -s -X POST http://localhost:5000/api/prices/fetch -H "Content-Type: application/json" -d '{"area":"SE3"}' >> /tmp/spotpris.log 2>&1
18 14 * * * curl -s -X POST http://localhost:5000/api/prices/fetch -H "Content-Type: application/json" -d '{"area":"SE4"}' >> /tmp/spotpris.log 2>&1
SPOT

echo ""
echo "# ── Väder var 6:e timme (alla zoner med area-tag) ──"
[ "$SKIP_WEATHER" = "0" ] && cat << 'WEATHER'
0 */6 * * * curl -s -X POST http://localhost:5000/api/weather/fetch -H "Content-Type: application/json" -d '{"lat":65.58,"lon":22.15,"area":"SE1","location":"Luleå"}' >> /tmp/vader.log 2>&1
5 */6 * * * curl -s -X POST http://localhost:5000/api/weather/fetch -H "Content-Type: application/json" -d '{"lat":62.39,"lon":17.31,"area":"SE2","location":"Sundsvall"}' >> /tmp/vader.log 2>&1
10 */6 * * * curl -s -X POST http://localhost:5000/api/weather/fetch -H "Content-Type: application/json" -d '{"lat":59.41,"lon":13.48,"area":"SE3","location":"Karlstad"}' >> /tmp/vader.log 2>&1
15 */6 * * * curl -s -X POST http://localhost:5000/api/weather/fetch -H "Content-Type: application/json" -d '{"lat":55.60,"lon":13.00,"area":"SE4","location":"Malmö"}' >> /tmp/vader.log 2>&1
WEATHER
) | crontab -

echo ""
echo "OK: Crontab installerad. Verifiera med:"
echo "  crontab -l"
