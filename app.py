from flask import Flask, Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, session, url_for
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from dotenv import load_dotenv
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import quote_plus
import csv
import io
import os
import re
import secrets

# =====================================
# 1. LOAD ENVIRONMENT VARIABLES
# =====================================
load_dotenv()

DB_USERNAME = os.getenv("DB_USERNAME")
DB_PASSWORD = quote_plus(os.getenv("DB_PASSWORD", ""))
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "3306")
DB_NAME = os.getenv("DB_NAME")

if not DB_USERNAME or not DB_NAME:
    raise RuntimeError("DB_USERNAME and DB_NAME must be set in .env")

DATABASE_URL = f"mysql+pymysql://{DB_USERNAME}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

# =====================================
# 2. FLASK APP CONFIGURATION
# =====================================
app = Flask(__name__)
app.config["SQLALCHEMY_DATABASE_URI"] = DATABASE_URL
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
db = SQLAlchemy(app)


# =====================================
# 3. STUDENT MODEL
# =====================================
class Student(db.Model):
    __tablename__ = "student"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    phone = db.Column(db.String(15), unique=True, nullable=False)
    age = db.Column(db.Integer, nullable=False)
    course = db.Column(db.String(100), nullable=False)
    date = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))


# =====================================
# 4. COMMON RESPONSE FUNCTIONS
# =====================================
def error_response(message, status_code):
    return jsonify({"success": False, "message": message}), status_code


def student_to_dict(student):
    return {
        "id": student.id,
        "name": student.name,
        "email": student.email,
        "phone": student.phone,
        "age": student.age,
        "course": student.course,
        "date": student.date.isoformat() if student.date else None
    }


# =====================================
# 5. INPUT VALIDATION
# =====================================
def validate_student_data(data, partial=False):
    if not isinstance(data, dict):
        return "Request body must be a JSON object"

    if not partial:
        for field in ["name", "email", "phone", "age", "course"]:
            if field not in data or data[field] is None or data[field] == "":
                return f"{field} is required"

    if partial and not data:
        return "At least one field is required"

    if "name" in data:
        if not isinstance(data["name"], str) or not data["name"].strip():
            return "Name must be a non-empty string"
        if len(data["name"].strip()) > 100:
            return "Name cannot exceed 100 characters"

    if "email" in data:
        if not isinstance(data["email"], str):
            return "Email must be a string"
        email = data["email"].strip()
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return "Invalid email format"
        if len(email) > 120:
            return "Email cannot exceed 120 characters"

    if "phone" in data:
        phone = data["phone"]
        if not isinstance(phone, (str, int)) or isinstance(phone, bool):
            return "Phone must be a string or number"
        if not re.fullmatch(r"\+?\d{7,15}", str(phone).strip()):
            return "Phone must contain 7 to 15 digits"

    if "age" in data:
        age = data["age"]
        if isinstance(age, bool) or not isinstance(age, int):
            return "Age must be an integer"
        if not 1 <= age <= 100:
            return "Age must be between 1 and 100"

    if "course" in data:
        if not isinstance(data["course"], str) or not data["course"].strip():
            return "Course must be a non-empty string"
        if len(data["course"].strip()) > 100:
            return "Course cannot exceed 100 characters"

    return None


# =====================================
# 6. CREATE STUDENT - POST
# =====================================
@app.route("/create", methods=["POST"])
def create_student():
    data = request.get_json(silent=True)
    error = validate_student_data(data)
    if error:
        return error_response(error, 400)

    student = Student(
        name=data["name"].strip(),
        email=data["email"].strip().lower(),
        phone=str(data["phone"]).strip(),
        age=data["age"],
        course=data["course"].strip()
    )

    try:
        db.session.add(student)
        db.session.commit()
        return jsonify({"success": True, 
                        "message": "Student created successfully",
                        "student": student_to_dict(student)
                        }), 201
        
    except IntegrityError:
        db.session.rollback()
        return error_response("Email or phone already exists", 409)
    except Exception:
        db.session.rollback()
        app.logger.exception("Error creating student")
        return error_response("Internal server error", 500)


# =====================================
# 7. GET ALL STUDENTS
# SEARCH + FILTER + SORT + PAGINATION
# =====================================
@app.route("/student", methods=["GET"])
def get_students():
    try:
        query = db.select(Student)

        search = request.args.get("search", "").strip()
        if search:
            query = query.where(or_(
                Student.name.ilike(f"%{search}%"),
                Student.email.ilike(f"%{search}%"),
                Student.course.ilike(f"%{search}%")
            ))

        course = request.args.get("course", "").strip()
        if course:
            query = query.where(Student.course.ilike(course))

        age = request.args.get("age")
        if age is not None:
            try:
                age = int(age)
                if not 1 <= age <= 100:
                    return error_response("Age filter must be between 1 and 100", 400)
            except ValueError:
                return error_response("Age filter must be an integer", 400)
            query = query.where(Student.age == age)

        sort_by = request.args.get("sort_by", "id")
        order = request.args.get("order", "asc").lower()
        allowed_sort_fields = {"id": Student.id, "name": Student.name,
                               "age": Student.age, "course": Student.course}

        if sort_by not in allowed_sort_fields:
            return error_response("Invalid sort_by field", 400)
        if order not in ["asc", "desc"]:
            return error_response("Order must be asc or desc", 400)

        sort_column = allowed_sort_fields[sort_by]
        query = query.order_by(sort_column.desc() if order == "desc" else sort_column.asc())

        try:
            page = int(request.args.get("page", 1))
            per_page = int(request.args.get("per_page", 5))
        except ValueError:
            return error_response("Page and per_page must be integers", 400)

        if page < 1:
            return error_response("Page must be at least 1", 400)
        if per_page < 1:
            return error_response("per_page must be at least 1", 400)

        pagination = db.paginate(query, page=page, per_page=min(per_page, 100), error_out=False)

        return jsonify({
            "success": True,
            "students": [student_to_dict(s) for s in pagination.items],
            "pagination": {
                "page": pagination.page,
                "per_page": pagination.per_page,
                "total_students": pagination.total,
                "total_pages": pagination.pages,
                "has_next": pagination.has_next,
                "has_previous": pagination.has_prev,
                "next_page": pagination.next_num,
                "previous_page": pagination.prev_num
            }
        }), 200

    except Exception:
        db.session.rollback()
        app.logger.exception("Error fetching students")
        return error_response("Internal server error", 500)


# =====================================
# 8. GET SINGLE STUDENT
# =====================================
@app.route("/student/<int:user_id>", methods=["GET"])
def get_student(user_id):
    try:
        student = db.session.get(Student, user_id)
        if not student:
            return error_response("Student not found", 404)
        return jsonify({"success": True, "student": student_to_dict(student)}), 200
    except Exception:
        db.session.rollback()
        app.logger.exception("Error fetching student")
        return error_response("Internal server error", 500)


# =====================================
# 9. UPDATE STUDENT - PUT
# =====================================
@app.route("/update/<int:user_id>", methods=["PUT"])
def update_student(user_id):
    student = db.session.get(Student, user_id)
    if not student:
        return error_response("Student not found", 404)

    data = request.get_json(silent=True)
    error = validate_student_data(data, partial=True)
    if error:
        return error_response(error, 400)

    try:
        if "name" in data:
            student.name = data["name"].strip()
        if "email" in data:
            student.email = data["email"].strip().lower()
        if "phone" in data:
            student.phone = str(data["phone"]).strip()
        if "age" in data:
            student.age = data["age"]
        if "course" in data:
            student.course = data["course"].strip()

        db.session.commit()
        return jsonify({"success": True, "message": "Student updated successfully",
                        "student": student_to_dict(student)}), 200
    except IntegrityError:
        db.session.rollback()
        return error_response("Email or phone already exists", 409)
    except Exception:
        db.session.rollback()
        app.logger.exception("Error updating student")
        return error_response("Internal server error", 500)


# =====================================
# 10. DELETE STUDENT
# =====================================
@app.route("/delete/<int:user_id>", methods=["DELETE"])
def delete_student(user_id):
    try:
        student = db.session.get(Student, user_id)
        if not student:
            return error_response("Student not found", 404)
        db.session.delete(student)
        db.session.commit()
        return jsonify({"success": True, "message": "Student deleted successfully"}), 200
    except Exception:
        db.session.rollback()
        app.logger.exception("Error deleting student")
        return error_response("Internal server error", 500)


# =====================================
# 11. GLOBAL ERROR HANDLERS
# =====================================
@app.errorhandler(404)
def not_found(error):
    return error_response("Resource not found", 404)


@app.errorhandler(405)
def method_not_allowed(error):
    return error_response("Method not allowed", 405)


@app.errorhandler(500)
def internal_server_error(error):
    db.session.rollback()
    app.logger.exception("Unhandled internal server error")
    return error_response("Internal server error", 500)


# =====================================
# 12. HOME ROUTE
# =====================================
@app.route("/", methods=["GET"])
def home():
    return jsonify({"success": True, 
                    "message": "Student Management API is running"}), 200


# =====================================
# 13. WEB PAGES (JINJA) Using Ai
# =====================================
web = Blueprint("web", __name__, url_prefix="/portal")
FIELDS = ("name", "email", "phone", "age", "course")
SORTS = {"name": Student.name, "age": Student.age, "course": Student.course, "id": Student.id}


def csrf_token() -> str:
    return session.setdefault("csrf", secrets.token_hex(16))


@web.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not secrets.compare_digest(sent.encode(), csrf_token().encode()):
            abort(400, "Your form expired. Reload the page and try again.")


@web.get("/")
def overview():
    students = db.session.scalars(db.select(Student)).all()
    courses = Counter(s.course.title() for s in students).most_common(6)
    average = sum(s.age for s in students) / len(students) if students else 0
    total_courses = len({s.course.lower() for s in students})
    return render_template("overview.html", total=len(students), courses=courses,
                           total_courses=total_courses, average=average)


@web.get("/students")
def students():
    args = request.args
    search = args.get("search", "").strip()
    course = args.get("course", "")
    age = args.get("age", type=int)
    sort = args.get("sort", "name")
    order = args.get("order", "asc")

    query = db.select(Student)
    if search:
        query = query.where(or_(*(column.icontains(search, autoescape=True)
                                  for column in (Student.name, Student.email, Student.course))))
    if course:
        query = query.where(db.func.lower(Student.course) == course.lower())
    if age is not None:
        query = query.where(Student.age == age)

    column = SORTS.get(sort, Student.name)
    query = query.order_by(column.desc() if order == "desc" else column.asc(), Student.id)
    page = db.paginate(query, page=max(args.get("page", 1, type=int), 1), per_page=9, error_out=False)
    if page.pages and page.page > page.pages:
        return redirect(url_for("web.students", **{**args.to_dict(), "page": page.pages}))

    courses = sorted({c.title() for c in db.session.scalars(db.select(Student.course))})
    filters = {"search": search, "course": course, "age": age, "sort": sort, "order": order}
    return render_template("students.html", page=page, courses=courses, filters=filters)


def save(student: Student, data: dict) -> str | None:
    """Validate and store the form. Returns an error message on failure."""
    age = data["age"]
    values = {**data, "age": int(age) if age.isdecimal() else age or None}
    error = validate_student_data(values)
    if error:
        return error
    for field in FIELDS:
        value = values[field]
        setattr(student, field, value.strip() if isinstance(value, str) else value)
    student.email = student.email.lower()
    try:
        db.session.add(student)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return "Email or phone already exists"
    return None


@web.route("/students/new", methods=["GET", "POST"], defaults={"student_id": None})
@web.route("/students/<int:student_id>/edit", methods=["GET", "POST"])
def student_form(student_id):
    student = db.get_or_404(Student, student_id) if student_id else Student()
    error = None
    if request.method == "POST":
        data = {field: request.form.get(field, "").strip() for field in FIELDS}
        data["phone"] = data["phone"].replace(" ", "").replace("-", "")
        error = save(student, data)
        if not error:
            flash("Changes saved" if student_id else "Student added")
            return redirect(url_for("web.students"))
    else:
        data = {field: getattr(student, field) or "" for field in FIELDS}
    return render_template("form.html", data=data, error=error, editing=bool(student_id))


@web.post("/students/<int:student_id>/delete")
def delete(student_id):
    db.session.delete(db.get_or_404(Student, student_id))
    db.session.commit()
    flash("Student deleted")
    return redirect(url_for("web.students"))


@web.get("/students/export.csv")
def export():
    def safe(value):  # stop spreadsheet formula injection
        text = str(value)
        return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(FIELDS)
    for s in db.session.scalars(db.select(Student).order_by(Student.id)):
        writer.writerow(safe(getattr(s, field)) for field in FIELDS)
    return Response(buffer.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=students.csv"})


app.secret_key = os.getenv("SECRET_KEY") or secrets.token_hex(32)
app.jinja_env.globals["csrf_token"] = csrf_token
app.register_blueprint(web)

# =====================================
# 14. DATABASE CREATE AND RUN APP
# =====================================
if __name__ == "__main__":
    with app.app_context():
        db.create_all()

    print("Open http://127.0.0.1:5000/portal/")
    app.run()
