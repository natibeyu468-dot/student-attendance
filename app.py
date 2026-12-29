from flask import Flask, render_template, request, redirect, url_for, session, flash, send_file
import mysql.connector
import io
import os
import uuid
import boto3
from botocore.exceptions import BotoCoreError, ClientError
from datetime import date
from flask_wtf.csrf import CSRFProtect
from functools import wraps
from dotenv import load_dotenv
from werkzeug.security import check_password_hash, generate_password_hash

load_dotenv()
app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "change-this-secret-before-deployment")
csrf = CSRFProtect(app)

# Excuse note files are stored in S3 (LocalStack on your own computer).
BUCKET = os.getenv("S3_BUCKET", "attendance-excuse-notes")
ALLOWED_EXTENSIONS = {"pdf", "png", "jpg", "jpeg"}
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024  # 5 MB


def s3():
    # "test" is the dummy key LocalStack accepts. It is not a real AWS key.
    return boto3.client("s3",
                        endpoint_url=os.getenv("S3_ENDPOINT", "http://localhost:4566"),
                        region_name="us-east-1",
                        aws_access_key_id="test",
                        aws_secret_access_key="test")


def save_file(file, stored_name):
    s3().upload_fileobj(file, BUCKET, stored_name)


def remove_files(stored_names):
    for name in stored_names:
        try:
            s3().delete_object(Bucket=BUCKET, Key=name)
        except (BotoCoreError, ClientError) as e:
            app.logger.error("S3 delete error: %s", e)


@app.errorhandler(413)
def file_too_large(error):
    flash("The file is too large. The limit is 5 MB.", "error")
    return redirect(url_for("dashboard"))


def db():
    return mysql.connector.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "root"),
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "attendance_db")
    )


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in first.", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def role_required(role):
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if session.get("role") != role:
                flash("You are not authorized to access that page.", "error")
                return redirect(url_for("dashboard"))
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.before_request
def block_inactive_users():
    if "user_id" not in session or request.endpoint == "static":
        return
    conn = db()
    cur = conn.cursor()
    cur.execute("SELECT is_active FROM users WHERE id=%s", (session["user_id"],))
    row = cur.fetchone()
    cur.close(); conn.close()
    if not row or not row[0]:
        session.clear()
        flash("Your account has been deactivated.", "error")
        return redirect(url_for("login"))


@app.route("/", methods=["GET", "POST"])
@app.route("/login", methods=["GET", "POST"])
def login():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        conn = cur = None
        try:
            conn = db()
            cur = conn.cursor(dictionary=True)
            cur.execute(
                "SELECT id, username, password, full_name, role FROM users WHERE username=%s AND is_active=1",
                (username,)
            )
            user = cur.fetchone()
            if user and check_password_hash(user["password"], password):
                session.clear()
                session.update({
                    "user_id": user["id"],
                    "username": user["username"],
                    "full_name": user["full_name"],
                    "role": user["role"]
                })
                return redirect(url_for("dashboard"))
            flash("Invalid username or password.", "error")
        except mysql.connector.Error as e:
            flash("Database connection error. Check MySQL and your .env settings.", "error")
            app.logger.error("Login database error: %s", e)
        finally:
            if cur: cur.close()
            if conn and conn.is_connected(): conn.close()
    return render_template("login.html")


@app.route("/dashboard")
@login_required
def dashboard():
    role = session.get("role")
    if role == "admin": return redirect(url_for("admin_dashboard"))
    if role == "teacher": return redirect(url_for("teacher_dashboard"))
    if role == "student": return redirect(url_for("student_dashboard"))
    session.clear()
    return redirect(url_for("login"))


@app.route("/admin")
@login_required
@role_required("admin")
def admin_dashboard():
    conn = db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT COUNT(*) AS n FROM users WHERE role='student' AND is_active=1")
    students = cur.fetchone()["n"]
    cur.execute("SELECT COUNT(*) AS n FROM users WHERE role='teacher' AND is_active=1")
    teachers = cur.fetchone()["n"]
    cur.execute("SELECT COUNT(*) AS n FROM courses")
    courses = cur.fetchone()["n"]
    cur.execute("SELECT COUNT(*) AS n FROM attendance")
    records = cur.fetchone()["n"]
    cur.close(); conn.close()
    return render_template("admin.html", students=students, teachers=teachers,
                           courses=courses, records=records)


@app.route("/admin/users", methods=["GET", "POST"])
@login_required
@role_required("admin")
def manage_users():
    conn = db()
    cur = conn.cursor(dictionary=True)
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "")
        if not full_name or not username or len(password) < 8 or role not in ("teacher", "student"):
            flash("Enter all fields. Password must be at least 8 characters; role must be Teacher or Student.", "error")
        else:
            try:
                cur.execute(
                    "INSERT INTO users (username,password,full_name,role) VALUES (%s,%s,%s,%s)",
                    (username, generate_password_hash(password), full_name, role)
                )
                conn.commit()
                flash(f"{role.capitalize()} account created successfully.", "success")
            except mysql.connector.IntegrityError:
                conn.rollback()
                flash("That username already exists.", "error")
        cur.close(); conn.close()
        return redirect(url_for("manage_users"))

    cur.execute("SELECT id, full_name, username, role, is_active FROM users WHERE role IN ('teacher','student') ORDER BY role, full_name")
    users = cur.fetchall()
    cur.close(); conn.close()
    return render_template("users.html", users=users)


@app.route("/admin/users/<int:user_id>/toggle", methods=["POST"])
@login_required
@role_required("admin")
def toggle_user(user_id):
    conn = db(); cur = conn.cursor()
    cur.execute("UPDATE users SET is_active = IF(is_active=1,0,1) WHERE id=%s AND role IN ('teacher','student')", (user_id,))
    conn.commit()
    cur.close(); conn.close()
    flash("User status updated.", "success")
    return redirect(url_for("manage_users"))


@app.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST"])
@login_required
@role_required("admin")
def edit_user(user_id):
    conn = db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, full_name, username, role FROM users WHERE id=%s AND role IN ('teacher','student')", (user_id,))
    user = cur.fetchone()
    if not user:
        cur.close(); conn.close()
        flash("User not found.", "error")
        return redirect(url_for("manage_users"))

    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not full_name or not username or (password and len(password) < 8):
            flash("Name and username are required. A new password needs at least 8 characters.", "error")
        else:
            try:
                cur.execute("UPDATE users SET full_name=%s, username=%s WHERE id=%s",
                            (full_name, username, user_id))
                if password:
                    cur.execute("UPDATE users SET password=%s WHERE id=%s",
                                (generate_password_hash(password), user_id))
                conn.commit()
                cur.close(); conn.close()
                flash("User updated.", "success")
                return redirect(url_for("manage_users"))
            except mysql.connector.IntegrityError:
                conn.rollback()
                flash("That username already exists.", "error")
    cur.close(); conn.close()
    return render_template("edit_user.html", user=user)


@app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_user(user_id):
    conn = db(); cur = conn.cursor()
    cur.execute("SELECT stored_name FROM excuse_notes WHERE student_id=%s", (user_id,))
    files = [row[0] for row in cur.fetchall()]
    try:
        cur.execute("DELETE FROM users WHERE id=%s AND role IN ('teacher','student')", (user_id,))
        conn.commit()
        remove_files(files)
        flash("User deleted.", "success")
    except mysql.connector.IntegrityError:
        conn.rollback()
        flash("This teacher has saved attendance, so deactivate the account instead.", "error")
    cur.close(); conn.close()
    return redirect(url_for("manage_users"))


@app.route("/admin/courses", methods=["GET", "POST"])
@login_required
@role_required("admin")
def manage_courses():
    conn = db()
    cur = conn.cursor(dictionary=True)
    if request.method == "POST":
        code = request.form.get("code", "").strip()
        name = request.form.get("name", "").strip()
        teacher_id = request.form.get("teacher_id") or None
        try:
            cur.execute("INSERT INTO courses (course_code, course_name, teacher_id) VALUES (%s,%s,%s)",
                        (code, name, teacher_id))
            conn.commit()
            flash("Course created successfully.", "success")
        except mysql.connector.IntegrityError:
            conn.rollback()
            flash("Course code already exists or selected teacher is invalid.", "error")
        cur.close(); conn.close()
        return redirect(url_for("manage_courses"))

    cur.execute("SELECT id, full_name FROM users WHERE role='teacher' AND is_active=1 ORDER BY full_name")
    teachers = cur.fetchall()
    cur.execute("""SELECT c.id,c.course_code,c.course_name,u.full_name AS teacher_name
                   FROM courses c LEFT JOIN users u ON c.teacher_id=u.id ORDER BY c.course_code""")
    courses = cur.fetchall()
    cur.close(); conn.close()
    return render_template("courses.html", teachers=teachers, courses=courses)


@app.route("/admin/courses/<int:course_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_course(course_id):
    conn = db(); cur = conn.cursor()
    cur.execute("SELECT stored_name FROM excuse_notes WHERE course_id=%s", (course_id,))
    files = [row[0] for row in cur.fetchall()]
    cur.execute("DELETE FROM courses WHERE id=%s", (course_id,))
    conn.commit()
    remove_files(files)
    cur.close(); conn.close()
    flash("Course deleted.", "success")
    return redirect(url_for("manage_courses"))


@app.route("/admin/courses/<int:course_id>/edit", methods=["GET", "POST"])
@login_required
@role_required("admin")
def edit_course(course_id):
    conn = db()
    cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, course_code, course_name, teacher_id FROM courses WHERE id=%s", (course_id,))
    course = cur.fetchone()
    if not course:
        cur.close(); conn.close()
        flash("Course not found.", "error")
        return redirect(url_for("manage_courses"))

    if request.method == "POST":
        code = request.form.get("code", "").strip()
        name = request.form.get("name", "").strip()
        teacher_id = request.form.get("teacher_id") or None
        if not code or not name:
            flash("Course code and name are required.", "error")
        else:
            try:
                cur.execute("UPDATE courses SET course_code=%s, course_name=%s, teacher_id=%s WHERE id=%s",
                            (code, name, teacher_id, course_id))
                conn.commit()
                cur.close(); conn.close()
                flash("Course updated.", "success")
                return redirect(url_for("manage_courses"))
            except mysql.connector.IntegrityError:
                conn.rollback()
                flash("Course code already exists or selected teacher is invalid.", "error")

    cur.execute("SELECT id, full_name FROM users WHERE role='teacher' AND (is_active=1 OR id=%s) ORDER BY full_name",
                (course["teacher_id"],))
    teachers = cur.fetchall()
    cur.close(); conn.close()
    return render_template("edit_course.html", course=course, teachers=teachers)


@app.route("/admin/enrollments", methods=["GET", "POST"])
@login_required
@role_required("admin")
def manage_enrollments():
    conn = db()
    cur = conn.cursor(dictionary=True)
    if request.method == "POST":
        student_id = request.form.get("student_id")
        course_id = request.form.get("course_id")
        try:
            cur.execute("INSERT INTO enrollments (student_id, course_id) VALUES (%s,%s)", (student_id, course_id))
            conn.commit()
            flash("Student enrolled in course.", "success")
        except mysql.connector.IntegrityError:
            conn.rollback()
            flash("This student is already enrolled in that course, or the selection is invalid.", "error")
        cur.close(); conn.close()
        return redirect(url_for("manage_enrollments"))

    cur.execute("SELECT id,full_name FROM users WHERE role='student' AND is_active=1 ORDER BY full_name")
    students = cur.fetchall()
    cur.execute("SELECT id,course_code,course_name FROM courses ORDER BY course_code")
    courses = cur.fetchall()
    cur.execute("""SELECT e.id,s.full_name AS student_name,c.course_code,c.course_name
                   FROM enrollments e JOIN users s ON e.student_id=s.id
                   JOIN courses c ON e.course_id=c.id ORDER BY c.course_code,s.full_name""")
    enrollments = cur.fetchall()
    cur.close(); conn.close()
    return render_template("enrollments.html", students=students, courses=courses, enrollments=enrollments)


@app.route("/admin/enrollments/<int:enrollment_id>/delete", methods=["POST"])
@login_required
@role_required("admin")
def delete_enrollment(enrollment_id):
    conn=db(); cur=conn.cursor()
    cur.execute("DELETE FROM enrollments WHERE id=%s", (enrollment_id,))
    conn.commit(); cur.close(); conn.close()
    flash("Enrollment removed.", "success")
    return redirect(url_for("manage_enrollments"))


@app.route("/teacher")
@login_required
@role_required("teacher")
def teacher_dashboard():
    conn=db(); cur=conn.cursor(dictionary=True)
    cur.execute("""SELECT c.id,c.course_code,c.course_name,
                   (SELECT COUNT(*) FROM enrollments e WHERE e.course_id=c.id) AS student_count
                   FROM courses c WHERE c.teacher_id=%s ORDER BY c.course_code""", (session["user_id"],))
    courses=cur.fetchall()
    cur.close(); conn.close()
    return render_template("teacher.html", courses=courses)


@app.route("/teacher/course/<int:course_id>", methods=["GET", "POST"])
@login_required
@role_required("teacher")
def take_attendance(course_id):
    conn=db(); cur=conn.cursor(dictionary=True)
    cur.execute("SELECT id,course_code,course_name FROM courses WHERE id=%s AND teacher_id=%s",
                (course_id,session["user_id"]))
    course=cur.fetchone()
    if not course:
        cur.close(); conn.close()
        flash("Course not found or not assigned to you.", "error")
        return redirect(url_for("teacher_dashboard"))

    if request.method == "POST":
        attendance_date=request.form.get("attendance_date")
        statuses=request.form.getlist("status")
        student_ids=request.form.getlist("student_id")
        try:
            cur.execute("SELECT student_id FROM enrollments WHERE course_id=%s", (course_id,))
            enrolled = {str(row["student_id"]) for row in cur.fetchall()}
            for sid, status in zip(student_ids, statuses):
                if sid in enrolled and status in ("Present","Absent"):
                    cur.execute("""INSERT INTO attendance (student_id,course_id,attendance_date,status,marked_by)
                                   VALUES (%s,%s,%s,%s,%s)
                                   ON DUPLICATE KEY UPDATE status=VALUES(status), marked_by=VALUES(marked_by)""",
                                (sid,course_id,attendance_date,status,session["user_id"]))
            conn.commit()
            flash("Attendance saved successfully.", "success")
        except mysql.connector.Error as e:
            conn.rollback()
            app.logger.error("Attendance save error: %s", e)
            flash("Could not save attendance. Check the database setup.", "error")
        cur.close(); conn.close()
        return redirect(url_for("take_attendance", course_id=course_id, date=attendance_date))

    selected_date=request.args.get("date") or __import__("datetime").date.today().isoformat()
    cur.execute("""SELECT u.id,u.full_name,a.status
                   FROM enrollments e JOIN users u ON e.student_id=u.id
                   LEFT JOIN attendance a ON a.student_id=u.id AND a.course_id=e.course_id
                       AND a.attendance_date=%s
                   WHERE e.course_id=%s AND u.is_active=1 ORDER BY u.full_name""",
                (selected_date,course_id))
    students=cur.fetchall()
    cur.close(); conn.close()
    return render_template("attendance.html", course=course, students=students, selected_date=selected_date)


@app.route("/teacher/course/<int:course_id>/attendance/<int:student_id>/delete", methods=["POST"])
@login_required
@role_required("teacher")
def delete_attendance(course_id, student_id):
    attendance_date = request.form.get("attendance_date")
    conn = db(); cur = conn.cursor()
    cur.execute("""DELETE a FROM attendance a JOIN courses c ON a.course_id=c.id
                   WHERE a.course_id=%s AND a.student_id=%s AND a.attendance_date=%s
                   AND c.teacher_id=%s""",
                (course_id, student_id, attendance_date, session["user_id"]))
    deleted = cur.rowcount
    conn.commit()
    cur.close(); conn.close()
    if deleted:
        flash("Attendance record deleted.", "success")
    else:
        flash("No record found to delete.", "error")
    return redirect(url_for("take_attendance", course_id=course_id, date=attendance_date))


@app.route("/student")
@login_required
@role_required("student")
def student_dashboard():
    conn=db(); cur=conn.cursor(dictionary=True)
    cur.execute("""SELECT c.course_code,c.course_name,a.attendance_date,a.status
                   FROM attendance a JOIN courses c ON a.course_id=c.id
                   WHERE a.student_id=%s ORDER BY a.attendance_date DESC,c.course_code""",
                (session["user_id"],))
    records=cur.fetchall()
    cur.execute("SELECT COUNT(*) AS total, SUM(status='Present') AS present FROM attendance WHERE student_id=%s",
                (session["user_id"],))
    summary=cur.fetchone()
    total=summary["total"] or 0
    present=summary["present"] or 0
    percentage=round((present/total)*100,1) if total else 0
    cur.close(); conn.close()
    return render_template("student.html", records=records, total=total,
                           present=present, percentage=percentage)


@app.route("/student/notes", methods=["GET", "POST"])
@login_required
@role_required("student")
def student_notes():
    conn = db()
    cur = conn.cursor(dictionary=True)
    cur.execute("""SELECT c.id, c.course_code, c.course_name FROM enrollments e
                   JOIN courses c ON e.course_id=c.id WHERE e.student_id=%s ORDER BY c.course_code""",
                (session["user_id"],))
    courses = cur.fetchall()

    if request.method == "POST":
        course_id = request.form.get("course_id", "")
        reason = request.form.get("reason", "").strip()[:255]
        file = request.files.get("file")
        try:
            absence_date = date.fromisoformat(request.form.get("absence_date", ""))
        except ValueError:
            absence_date = None
        original_name = os.path.basename(file.filename)[-200:] if file and file.filename else ""
        extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""

        if course_id not in {str(c["id"]) for c in courses} or not absence_date or not reason:
            flash("Choose your course and date, and write a reason.", "error")
        elif extension not in ALLOWED_EXTENSIONS:
            flash("Attach a PDF, PNG or JPG file.", "error")
        else:
            stored_name = f"{uuid.uuid4().hex}.{extension}"
            try:
                save_file(file, stored_name)
            except (BotoCoreError, ClientError, boto3.exceptions.S3UploadFailedError) as e:
                app.logger.error("S3 upload error: %s", e)
                flash("Could not upload the file. Check that LocalStack is running.", "error")
                cur.close(); conn.close()
                return redirect(url_for("student_notes"))
            try:
                cur.execute("""INSERT INTO excuse_notes
                               (student_id, course_id, absence_date, reason, stored_name, original_name)
                               VALUES (%s,%s,%s,%s,%s,%s)""",
                            (session["user_id"], course_id, absence_date, reason, stored_name, original_name))
                conn.commit()
                flash("Excuse note uploaded.", "success")
            except mysql.connector.Error as e:
                conn.rollback()
                remove_files([stored_name])
                app.logger.error("Excuse note error: %s", e)
                flash("Could not save the note.", "error")
        cur.close(); conn.close()
        return redirect(url_for("student_notes"))

    cur.execute("""SELECT n.id, n.absence_date, n.reason, n.original_name, c.course_code
                   FROM excuse_notes n JOIN courses c ON n.course_id=c.id
                   WHERE n.student_id=%s ORDER BY n.absence_date DESC""", (session["user_id"],))
    notes = cur.fetchall()
    cur.close(); conn.close()
    return render_template("student_notes.html", courses=courses, notes=notes)


@app.route("/student/notes/<int:note_id>/delete", methods=["POST"])
@login_required
@role_required("student")
def delete_note(note_id):
    conn = db(); cur = conn.cursor()
    cur.execute("SELECT stored_name FROM excuse_notes WHERE id=%s AND student_id=%s",
                (note_id, session["user_id"]))
    row = cur.fetchone()
    if row:
        cur.execute("DELETE FROM excuse_notes WHERE id=%s", (note_id,))
        conn.commit()
        remove_files([row[0]])
        flash("Excuse note deleted.", "success")
    else:
        flash("Note not found.", "error")
    cur.close(); conn.close()
    return redirect(url_for("student_notes"))


@app.route("/teacher/course/<int:course_id>/notes")
@login_required
@role_required("teacher")
def course_notes(course_id):
    conn = db(); cur = conn.cursor(dictionary=True)
    cur.execute("SELECT id, course_code, course_name FROM courses WHERE id=%s AND teacher_id=%s",
                (course_id, session["user_id"]))
    course = cur.fetchone()
    if not course:
        cur.close(); conn.close()
        flash("Course not found or not assigned to you.", "error")
        return redirect(url_for("teacher_dashboard"))
    cur.execute("""SELECT n.id, n.absence_date, n.reason, n.original_name, u.full_name
                   FROM excuse_notes n JOIN users u ON n.student_id=u.id
                   WHERE n.course_id=%s ORDER BY n.absence_date DESC, u.full_name""", (course_id,))
    notes = cur.fetchall()
    cur.close(); conn.close()
    return render_template("course_notes.html", course=course, notes=notes)


@app.route("/notes/<int:note_id>/file")
@login_required
def download_note(note_id):
    conn = db(); cur = conn.cursor(dictionary=True)
    cur.execute("""SELECT n.student_id, n.stored_name, n.original_name, c.teacher_id
                   FROM excuse_notes n JOIN courses c ON n.course_id=c.id WHERE n.id=%s""", (note_id,))
    note = cur.fetchone()
    cur.close(); conn.close()
    # Only the student who uploaded it and the course teacher may open the file.
    owner = {"student": "student_id", "teacher": "teacher_id"}.get(session.get("role"))
    if not note or not owner or note[owner] != session["user_id"]:
        flash("You are not allowed to open that file.", "error")
        return redirect(url_for("dashboard"))
    try:
        data = s3().get_object(Bucket=BUCKET, Key=note["stored_name"])["Body"].read()
    except (BotoCoreError, ClientError) as e:
        app.logger.error("S3 download error: %s", e)
        flash("The file is not available in S3. Check that LocalStack is running.", "error")
        return redirect(url_for("dashboard"))
    return send_file(io.BytesIO(data), as_attachment=True, download_name=note["original_name"])


@app.route("/logout")
@login_required
def logout():
    session.clear()
    flash("You have logged out.", "success")
    return redirect(url_for("login"))


if __name__ == "__main__":
    # Local development only. Disable debug and use a production WSGI server when deploying.
    app.run(host="127.0.0.1", port=5000, debug=True)
