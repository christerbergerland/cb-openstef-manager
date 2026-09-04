#!/bin/bash
echo "$(date) - Applicerar SE-patchar..."
python -c "import openstef_se_patch; openstef_se_patch.apply()"
echo "$(date) - Kör initial träning..."
python /app/train_model.py || echo "$(date) - Träning misslyckades, fortsätter ändå"
echo "$(date) - Startar app..."
exec python /app/app.py
