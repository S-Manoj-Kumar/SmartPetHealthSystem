
from flask import Flask, render_template, request, redirect, url_for, jsonify, send_file
from werkzeug.middleware.proxy_fix import ProxyFix

import io
import os
import qrcode
import psycopg2

from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv

from datetime import datetime
from zoneinfo import ZoneInfo

load_dotenv()

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

DATABASE_URL = os.getenv("DATABASE_URL")


# -----------------------------
# DATABASE CONNECTION
# -----------------------------


from psycopg2.extras import RealDictCursor


class HybridRow(dict):

    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class HybridCursor:

    def __init__(self, cursor):
        self.cursor = cursor

    def execute(self, query, params=()):
        self.cursor.execute(query, params)
        return self

    def fetchone(self):
        row = self.cursor.fetchone()
        return HybridRow(row) if row is not None else None

    def fetchall(self):
        return [HybridRow(row) for row in self.cursor.fetchall()]

    def close(self):
        self.cursor.close()


class PostgreSQLConnection:

    def __init__(self):
        self.connection = psycopg2.connect(DATABASE_URL)

    def execute(self, query, params=()):
        query = query.replace("?", "%s")

        cursor = self.connection.cursor(
            cursor_factory=RealDictCursor
        )

        wrapped_cursor = HybridCursor(cursor)
        wrapped_cursor.execute(query, params)

        return wrapped_cursor

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.close()


def get_db_connection():

    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not configured")

    return PostgreSQLConnection()

# -----------------------------
# VERIFY DATABASE TABLES
# -----------------------------

def init_db():

    conn = get_db_connection()

    try:
        result = conn.execute("""
            SELECT COUNT(*)
            FROM information_schema.tables
            WHERE table_schema = 'public'
            AND table_name IN (
                'pets',
                'vaccinations',
                'medications',
                'health_records',
                'treatments',
                'reminders',
                'activity_records'
            )
        """).fetchone()

        if result[0] != 7:
            raise RuntimeError(
                "Required PostgreSQL tables are missing."
            )

        print("All 7 PostgreSQL tables verified successfully.")

    finally:
        conn.close()


# -----------------------------
# DASHBOARD
# -----------------------------


@app.route("/")
def home():

    conn = get_db_connection()

    # Get all registered pets
    pets = conn.execute(
        "SELECT * FROM pets ORDER BY id DESC"
    ).fetchall()

    # Count registered pets
    pet_count = conn.execute(
        "SELECT COUNT(*) FROM pets"
    ).fetchone()[0]

    # Count vaccination records
    vaccine_count = conn.execute(
        "SELECT COUNT(*) FROM vaccinations"
    ).fetchone()[0]

    # Count reminders
    reminder_count = conn.execute(
        "SELECT COUNT(*) FROM reminders"
    ).fetchone()[0]

    # Get all reminders
    reminders = conn.execute("""
        SELECT reminders.*, pets.name AS pet_name
        FROM reminders
        JOIN pets
        ON reminders.pet_id = pets.pet_id
        ORDER BY NULLIF(reminders.reminder_date, '') ASC NULLS LAST, reminders.id DESC
    """).fetchall()

    # Get latest activity record
    latest_activity = conn.execute("""
        SELECT
            activity_records.pet_id,
            pets.name,
            activity_records.activity_value,
            activity_records.activity_level,
            activity_records.recorded_at
        FROM activity_records
        JOIN pets
        ON activity_records.pet_id = pets.pet_id
        ORDER BY activity_records.recorded_at DESC,
                 activity_records.id DESC
        LIMIT 1
    """).fetchone()

    # Get the latest 10 activity records
    recent_activity = conn.execute("""
        SELECT
            activity_records.pet_id,
            pets.name,
            activity_records.activity_value,
            activity_records.activity_level,
            activity_records.recorded_at
        FROM activity_records
        JOIN pets
        ON activity_records.pet_id = pets.pet_id
        ORDER BY activity_records.recorded_at DESC,
                 activity_records.id DESC
        LIMIT 10
    """).fetchall()

    conn.close()

    return render_template(
        "index.html",
        pets=pets,
        pet_count=pet_count,
        vaccine_count=vaccine_count,
        reminder_count=reminder_count,
        reminders=reminders,
        latest_activity=latest_activity,
        recent_activity=recent_activity
    )

# -----------------------------
# REGISTER PET
# -----------------------------

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        name = request.form["name"]
        breed = request.form["breed"]
        age = request.form["age"]
        gender = request.form.get("gender", "")
        owner = request.form["owner"]
        phone = request.form["phone"]

        conn = get_db_connection()

        # Generate next Pet ID
        last_pet = conn.execute(
            "SELECT id FROM pets ORDER BY id DESC LIMIT 1"
        ).fetchone()

        if last_pet:
            next_number = last_pet["id"] + 1
        else:
            next_number = 1

        pet_id = f"SPH-{next_number:03d}"

        # Save pet
        conn.execute("""
            INSERT INTO pets
            (pet_id, name, breed, age, gender, owner, phone)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            pet_id,
            name,
            breed,
            age,
            gender,
            owner,
            phone
        ))

        conn.commit()
        conn.close()

        return redirect(
            url_for(
                "pet_profile",
                pet_id=pet_id
            )
        )

    return render_template("register_pet.html")


# -----------------------------
# DYNAMIC PET QR CODE
# -----------------------------

@app.route("/qr/<pet_id>.png")
def pet_qr(pet_id):

    conn = get_db_connection()

    try:
        pet = conn.execute(
            "SELECT pet_id FROM pets WHERE pet_id = ?",
            (pet_id,)
        ).fetchone()
    finally:
        conn.close()

    if pet is None:
        return "Pet not found", 404

    profile_url = url_for(
        "pet_profile",
        pet_id=pet["pet_id"],
        _external=True
    )

    qr = qrcode.make(profile_url)
    buffer = io.BytesIO()
    qr.save(buffer, format="PNG")
    buffer.seek(0)

    return send_file(buffer, mimetype="image/png")


# -----------------------------
# PET PROFILE
# -----------------------------

@app.route("/pet/<pet_id>")
def pet_profile(pet_id):

    conn = get_db_connection()

    # Get pet details
    pet = conn.execute(
        "SELECT * FROM pets WHERE pet_id = ?",
        (pet_id,)
    ).fetchone()

    if pet is None:
        conn.close()
        return "Pet not found", 404

    # Get latest activity for this pet
    latest_activity = conn.execute("""
        SELECT *
        FROM activity_records
        WHERE pet_id = ?
        ORDER BY id DESC
        LIMIT 1
    """, (pet_id,)).fetchone()

    # Get latest 10 activity readings for this pet
    recent_activity = conn.execute("""
        SELECT *
        FROM activity_records
        WHERE pet_id = ?
        ORDER BY id DESC
        LIMIT 10
    """, (pet_id,)).fetchall()

    conn.close()

    return render_template(
        "pet_profile.html",
        pet=pet,
        latest_activity=latest_activity,
        recent_activity=recent_activity
    )

# -----------------------------
# HEALTHCARE FORM VALIDATION HELPERS
# -----------------------------

def _parse_optional_date(raw_value, field_label):
    """Strip and validate an optional YYYY-MM-DD date string."""
    value = (raw_value or "").strip()
    if not value:
        return "", None, None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return value, None, f"{field_label} must be a valid date in YYYY-MM-DD format."
    return value, parsed, None


def _parse_required_date(raw_value, field_label):
    """Strip and validate a required YYYY-MM-DD date string."""
    value = (raw_value or "").strip()
    if not value:
        return "", None, f"{field_label} is required."
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return value, None, f"{field_label} must be a valid date in YYYY-MM-DD format."
    return value, parsed, None


def _require_text(raw_value, field_label):
    """Strip and require a non-empty text value."""
    value = (raw_value or "").strip()
    if not value:
        return "", f"{field_label} is required and cannot be blank."
    return value, None


# -----------------------------
# PET REMINDERS
# -----------------------------

@app.route("/pet/<pet_id>/reminders", methods=["GET", "POST"])
def pet_reminders(pet_id):

    conn = get_db_connection()

    # Find the pet
    pet = conn.execute(
        "SELECT * FROM pets WHERE pet_id = ?",
        (pet_id,)
    ).fetchone()

    if pet is None:
        conn.close()
        return "Pet not found", 404

    error = None
    form_data = {}

    # Add reminder
    if request.method == "POST":

        reminder_type, err = _require_text(request.form.get("reminder_type"), "Reminder type")
        reminder_date, _, date_err = _parse_required_date(request.form.get("reminder_date"), "Reminder date")
        description = (request.form.get("description") or "").strip()

        form_data = {
            "reminder_type": reminder_type,
            "reminder_date": reminder_date,
            "description": description,
        }
        error = err or date_err

        if not error:
            conn.execute("""
                INSERT INTO reminders
                (
                    pet_id,
                    reminder_type,
                    reminder_date,
                    description
                )
                VALUES (?, ?, ?, ?)
            """, (
                pet_id,
                reminder_type,
                reminder_date,
                description
            ))

            conn.commit()
            conn.close()

            # Redirect after POST so refresh doesn't duplicate the reminder
            return redirect(
                url_for(
                    "pet_reminders",
                    pet_id=pet_id
                )
            )

    # Get reminders for this pet
    reminders = conn.execute("""
        SELECT *
        FROM reminders
        WHERE pet_id = ?
        ORDER BY NULLIF(reminder_date, '') ASC NULLS LAST, id DESC
    """, (pet_id,)).fetchall()

        # Get latest activity record
    latest_activity = conn.execute("""
        SELECT
            activity_records.pet_id,
            pets.name,
            activity_records.activity_value,
            activity_records.activity_level,
            activity_records.recorded_at
        FROM activity_records
        JOIN pets
        ON activity_records.pet_id = pets.pet_id
        ORDER BY activity_records.recorded_at DESC
        LIMIT 1
    """).fetchone()


    conn.close()

    return render_template(
        "reminders.html",
        pet=pet,
        reminders=reminders,
        latest_activity=latest_activity,
        error=error,
        form_data=form_data
    ), (400 if error else 200)

# -----------------------------
# OLD PROFILE LINK
# -----------------------------

@app.route("/profile")
def profile():

    conn = get_db_connection()

    pet = conn.execute(
        "SELECT * FROM pets ORDER BY id DESC LIMIT 1"
    ).fetchone()

    conn.close()

    if pet is None:
        return redirect(url_for("register"))

    return redirect(
        url_for(
            "pet_profile",
            pet_id=pet["pet_id"]
        )
    )



# -----------------------------
# VACCINATIONS
# -----------------------------

@app.route("/vaccinations")
def vaccinations():

    conn = get_db_connection()

    records = conn.execute("""
        SELECT vaccinations.*, pets.name
        FROM vaccinations
        JOIN pets ON vaccinations.pet_id = pets.pet_id
        ORDER BY NULLIF(vaccinations.date_given, '') DESC NULLS LAST, vaccinations.id DESC
    """).fetchall()

    conn.close()

    return render_template(
        "vaccinations.html",
        records=records
    )



# -----------------------------
# PET VACCINATION RECORDS
# -----------------------------

@app.route("/pet/<pet_id>/vaccinations", methods=["GET", "POST"])
def pet_vaccinations(pet_id):

    conn = get_db_connection()

    # Find the pet
    pet = conn.execute(
        "SELECT * FROM pets WHERE pet_id = ?",
        (pet_id,)
    ).fetchone()

    if pet is None:
        conn.close()
        return "Pet not found", 404

    error = None
    form_data = {}

    # Add vaccination
    if request.method == "POST":

        vaccine_name, err = _require_text(request.form.get("vaccine_name"), "Vaccine name")
        date_given, date_given_obj, given_err = _parse_required_date(request.form.get("date_given"), "Date given")
        next_due_date, next_due_obj, due_err = _parse_optional_date(request.form.get("next_due_date"), "Next due date")
        veterinarian = (request.form.get("veterinarian") or "").strip()
        notes = (request.form.get("notes") or "").strip()

        form_data = {
            "vaccine_name": vaccine_name,
            "date_given": date_given,
            "next_due_date": next_due_date,
            "veterinarian": veterinarian,
            "notes": notes,
        }

        error = err or given_err or due_err
        if not error and date_given_obj and next_due_obj and next_due_obj < date_given_obj:
            error = "Next due date cannot be earlier than the date administered."

        if not error:
            conn.execute("""
                INSERT INTO vaccinations
                (
                    pet_id,
                    vaccine_name,
                    date_given,
                    next_due_date,
                    veterinarian,
                    notes
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                pet_id,
                vaccine_name,
                date_given,
                next_due_date,
                veterinarian,
                notes
            ))

            conn.commit()
            conn.close()

            return redirect(
                url_for(
                    "pet_vaccinations",
                    pet_id=pet_id
                )
            )

    # Get vaccination records for this pet
    records = conn.execute("""
        SELECT *
        FROM vaccinations
        WHERE pet_id = ?
        ORDER BY NULLIF(date_given, '') DESC NULLS LAST, id DESC
    """, (pet_id,)).fetchall()

    conn.close()

    return render_template(
        "pet_vaccinations.html",
        pet=pet,
        records=records,
        error=error,
        form_data=form_data
    ), (400 if error else 200)
# -----------------------------
# PET MEDICATIONS
# -----------------------------

@app.route("/pet/<pet_id>/medications", methods=["GET", "POST"])
def pet_medications(pet_id):

    conn = get_db_connection()

    # Find the pet
    pet = conn.execute(
        "SELECT * FROM pets WHERE pet_id = ?",
        (pet_id,)
    ).fetchone()

    if pet is None:
        conn.close()
        return "Pet not found", 404

    error = None
    form_data = {}

    # Add medication
    if request.method == "POST":

        medicine_name, err = _require_text(request.form.get("medicine_name"), "Medication name")
        dosage = (request.form.get("dosage") or "").strip()
        start_date, start_date_obj, start_err = _parse_optional_date(request.form.get("start_date"), "Start date")
        end_date, end_date_obj, end_err = _parse_optional_date(request.form.get("end_date"), "End date")
        veterinarian = (request.form.get("veterinarian") or "").strip()
        notes = (request.form.get("notes") or "").strip()

        form_data = {
            "medicine_name": medicine_name,
            "dosage": dosage,
            "start_date": start_date,
            "end_date": end_date,
            "veterinarian": veterinarian,
            "notes": notes,
        }

        error = err or start_err or end_err
        if not error and start_date_obj and end_date_obj and end_date_obj < start_date_obj:
            error = "End date cannot be earlier than the start date."

        if not error:
            conn.execute("""
                INSERT INTO medications
                (
                    pet_id,
                    medicine_name,
                    dosage,
                    start_date,
                    end_date,
                    veterinarian,
                    notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                pet_id,
                medicine_name,
                dosage,
                start_date,
                end_date,
                veterinarian,
                notes
            ))

            conn.commit()
            conn.close()

            return redirect(
                url_for(
                    "pet_medications",
                    pet_id=pet_id
                )
            )

    # Get medication records for this pet (deduplicate exact duplicates in UI without modifying DB)
    records = conn.execute("""
        SELECT id, pet_id, medicine_name, dosage, start_date, end_date, veterinarian, notes
        FROM (
            SELECT *,
                   ROW_NUMBER() OVER (
                       PARTITION BY pet_id, medicine_name, dosage, start_date, end_date, veterinarian, notes
                       ORDER BY id ASC
                   ) AS rn
            FROM medications
            WHERE pet_id = ?
        ) deduped
        WHERE rn = 1
        ORDER BY NULLIF(start_date, '') DESC NULLS LAST, id DESC
    """, (pet_id,)).fetchall()

    conn.close()

    return render_template(
        "pet_medications.html",
        pet=pet,
        records=records,
        error=error,
        form_data=form_data
    ), (400 if error else 200)

# -----------------------------
# PET HEALTH RECORDS
# -----------------------------

@app.route("/pet/<pet_id>/health-records", methods=["GET", "POST"])
def pet_health_records(pet_id):

    conn = get_db_connection()

    # Find the pet
    pet = conn.execute(
        "SELECT * FROM pets WHERE pet_id = ?",
        (pet_id,)
    ).fetchone()

    if pet is None:
        conn.close()
        return "Pet not found", 404

    error = None
    form_data = {}

    # Add health record
    if request.method == "POST":

        record_type, err = _require_text(request.form.get("record_type"), "Record type")
        record_date, _, date_err = _parse_required_date(request.form.get("record_date"), "Record date")
        description = (request.form.get("description") or "").strip()
        veterinarian = (request.form.get("veterinarian") or "").strip()
        notes = (request.form.get("notes") or "").strip()

        form_data = {
            "record_type": record_type,
            "record_date": record_date,
            "description": description,
            "veterinarian": veterinarian,
            "notes": notes,
        }

        error = err or date_err

        if not error:
            conn.execute("""
                INSERT INTO health_records
                (
                    pet_id,
                    record_type,
                    record_date,
                    description,
                    veterinarian,
                    notes
                )
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                pet_id,
                record_type,
                record_date,
                description,
                veterinarian,
                notes
            ))

            conn.commit()
            conn.close()

            return redirect(url_for("pet_health_records", pet_id=pet_id))

    # Get health records for this pet (deduplicate exact duplicates in UI without modifying DB)
    records = conn.execute("""
        SELECT id, pet_id, record_type, record_date, description, veterinarian, notes
        FROM (
            SELECT *,
                   ROW_NUMBER() OVER (
                       PARTITION BY pet_id, record_type, record_date, description, veterinarian, notes
                       ORDER BY id ASC
                   ) AS rn
            FROM health_records
            WHERE pet_id = ?
        ) deduped
        WHERE rn = 1
        ORDER BY NULLIF(record_date, '') DESC NULLS LAST, id DESC
    """, (pet_id,)).fetchall()

    conn.close()

    return render_template(
        "pet_health_records.html",
        pet=pet,
        records=records,
        error=error,
        form_data=form_data
    ), (400 if error else 200)
# -----------------------------
# PET TREATMENT HISTORY
# -----------------------------

@app.route("/pet/<pet_id>/treatments", methods=["GET", "POST"])
def pet_treatments(pet_id):

    conn = get_db_connection()

    # Find the pet
    pet = conn.execute(
        "SELECT * FROM pets WHERE pet_id = ?",
        (pet_id,)
    ).fetchone()

    if pet is None:
        conn.close()
        return "Pet not found", 404

    error = None
    form_data = {}

    # Add treatment
    if request.method == "POST":

        treatment_name, err = _require_text(request.form.get("treatment_name"), "Treatment name")
        treatment_date, _, date_err = _parse_required_date(request.form.get("treatment_date"), "Treatment date")
        veterinarian = (request.form.get("veterinarian") or "").strip()
        notes = (request.form.get("notes") or "").strip()

        form_data = {
            "treatment_name": treatment_name,
            "treatment_date": treatment_date,
            "veterinarian": veterinarian,
            "notes": notes,
        }

        error = err or date_err

        if not error:
            conn.execute("""
                INSERT INTO treatments
                (
                    pet_id,
                    treatment_name,
                    treatment_date,
                    veterinarian,
                    notes
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                pet_id,
                treatment_name,
                treatment_date,
                veterinarian,
                notes
            ))

            conn.commit()
            conn.close()

            return redirect(
                url_for(
                    "pet_treatments",
                    pet_id=pet_id
                )
            )

    # Get treatment records for this pet
    records = conn.execute("""
        SELECT *
        FROM treatments
        WHERE pet_id = ?
        ORDER BY NULLIF(treatment_date, '') DESC NULLS LAST, id DESC
    """, (pet_id,)).fetchall()

    conn.close()

    return render_template(
        "treatments.html",
        pet=pet,
        records=records,
        error=error,
        form_data=form_data
    ), (400 if error else 200)

# -----------------------------
# ESP32 ACTIVITY API
# -----------------------------

@app.route("/api/activity", methods=["POST"])
def receive_activity():

    data = request.get_json()

    if not data:
        return jsonify({
            "success": False,
            "message": "No data received"
        }), 400

    pet_id = data.get("pet_id")
    activity_value = data.get("activity_value")
    activity_level = data.get("activity_level")

    if not pet_id or activity_value is None:
        return jsonify({
            "success": False,
            "message": "Missing pet_id or activity_value"
        }), 400

    from datetime import datetime

    recorded_at = datetime.now(
    ZoneInfo("Asia/Kolkata")
).strftime(
    "%Y-%m-%d %H:%M:%S"
)
    conn = get_db_connection()

    # Check whether the pet exists
    pet = conn.execute(
        "SELECT * FROM pets WHERE pet_id = ?",
        (pet_id,)
    ).fetchone()

    if pet is None:
        conn.close()

        return jsonify({
            "success": False,
            "message": "Pet not found"
        }), 404

    # Store activity record
    conn.execute("""
        INSERT INTO activity_records
        (
            pet_id,
            activity_value,
            activity_level,
            recorded_at
        )
        VALUES (?, ?, ?, ?)
    """, (
        pet_id,
        activity_value,
        activity_level,
        recorded_at
    ))

    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "message": "Activity recorded successfully"
    })


# -----------------------------
# GET LATEST ACTIVITY READINGS
# -----------------------------

@app.route("/api/activity/latest", methods=["GET"])
def get_latest_activity():

    conn = get_db_connection()

    readings = conn.execute("""
        SELECT
            activity_records.pet_id,
            pets.name AS pet_name,
            activity_records.activity_value,
            activity_records.activity_level,
            activity_records.recorded_at
        FROM activity_records
        JOIN pets
        ON pets.pet_id = activity_records.pet_id
        ORDER BY activity_records.id DESC
        LIMIT 10
    """).fetchall()

    conn.close()

    return jsonify({
        "success": True,
        "readings": [dict(record) for record in readings]
    })



# -----------------------------
# START APPLICATION
# -----------------------------

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)