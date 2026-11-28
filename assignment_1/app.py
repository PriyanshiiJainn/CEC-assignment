# ICU Monitor - very basic Flask app for CC3305 Assignment 1
import random
from flask import Flask, jsonify

app = Flask(__name__)
BEDS = ["Bed-1", "Bed-2", "Bed-3"]


def vitals(bed):
    hr = random.randint(50, 130)    # heart rate (bpm)
    spo2 = random.randint(85, 100)  # oxygen level (%)
    alert = hr > 120 or hr < 60 or spo2 < 90
    return {"bed": bed, "heart_rate": hr, "spo2": spo2,
            "status": "ALERT" if alert else "Normal"}


@app.route("/")
def home():
    rows = "".join(
        f"<tr><td>{v['bed']}</td><td>{v['heart_rate']}</td>"
        f"<td>{v['spo2']}</td><td>{v['status']}</td></tr>"
        for v in map(vitals, BEDS))
    return ("<h2>ICU Monitor (running in Docker)</h2>"
            "<table border=1 cellpadding=8><tr><th>Bed</th><th>Heart Rate</th>"
            f"<th>SpO2 %</th><th>Status</th></tr>{rows}</table>"
            "<p>Refresh the page for new readings.</p>")


@app.route("/vitals")
def vitals_json():
    return jsonify([vitals(b) for b in BEDS])


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
