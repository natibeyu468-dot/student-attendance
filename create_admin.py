import os
import getpass
import mysql.connector
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

load_dotenv()

conn = mysql.connector.connect(
    host=os.getenv("DB_HOST", "localhost"),
    port=int(os.getenv("DB_PORT", "3306")),
    user=os.getenv("DB_USER", "root"),
    password=os.getenv("DB_PASSWORD", ""),
    database=os.getenv("DB_NAME", "attendance_db")
)
cur = conn.cursor()
username = input("Admin username: ").strip()
full_name = input("Admin full name: ").strip()
password = getpass.getpass("Admin password (minimum 8 characters): ")

if not username or not full_name or len(password) < 8:
    print("Username and full name are required; password must be at least 8 characters.")
else:
    try:
        cur.execute(
            "INSERT INTO users (username,password,full_name,role) VALUES (%s,%s,%s,'admin')",
            (username, generate_password_hash(password), full_name)
        )
        conn.commit()
        print("Admin account created successfully.")
    except mysql.connector.IntegrityError:
        conn.rollback()
        print("Username already exists.")
cur.close()
conn.close()
