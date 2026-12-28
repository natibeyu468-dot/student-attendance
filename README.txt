CLOUD-BASED STUDENT ATTENDANCE MANAGEMENT SYSTEM
Full local prototype: Admin, Teacher, Student, Courses, Enrollments, Manual Attendance

FEATURES
ADMIN
- Admin dashboard with counts
- Create teacher and student accounts
- Activate/deactivate user accounts
- Create courses and assign teachers
- Enroll students in courses
- Remove enrollments and delete courses

TEACHER
- View assigned courses
- View enrolled students
- Select attendance date
- Mark each student Present or Absent
- Save or update attendance for a course/date

STUDENT
- View attendance history
- View total records, present count and attendance percentage

REQUIREMENTS
- Python 3
- MySQL Server and MySQL Workbench
- VS Code or another editor

SETUP ON WINDOWS
1. Extract the ZIP and open the Cloud_Student_Attendance folder in VS Code.
2. Open MySQL Workbench. For a NEW database, execute the complete database.sql script.
   If you already created the earlier Part 1 database, first run upgrade_part1.sql
   (only if the is_active column is not already present), then execute database.sql.
   Back up any important data first.
3. In VS Code terminal:
      python -m venv venv
      venv\Scripts\activate
      pip install -r requirements.txt
4. Copy .env.example to a file named .env.
5. Edit .env and enter your MySQL username and password.
6. Create the first admin:
      python create_admin.py
7. Start the website:
      python app.py
8. Open:
      http://127.0.0.1:5000

FIRST USE
- Log in as the admin account you created.
- Admin > Users: create teacher and student accounts.
- Admin > Courses: create courses and assign a teacher.
- Admin > Enrollments: enroll students in courses.
- Log out and log in as the assigned teacher to record attendance.
- Log out and log in as a student to see attendance history.

IMPORTANT SECURITY NOTES
- The .env file contains secrets. Never upload it to GitHub or share it.
- Use a strong SECRET_KEY and strong user passwords.
- This is a learning/local prototype. Before real institutional use, add CSRF protection,
  password reset, audit logs, stronger validation, backups, and production server settings.
- app.py uses Flask debug mode for local development only. Disable it before deployment.
- This package is not yet deployed to AWS. AWS deployment is a separate project step.
