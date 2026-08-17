#!/bin/bash
echo "$(date) - Kör initial träning..."
python /app/train_model.py || echo "$(date) - Träning misslyckades, fortsätter ändå"
echo "$(date) - Startar app..."
exec python /app/app.py
