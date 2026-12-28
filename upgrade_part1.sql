USE attendance_db;

-- Run this only if you already created the earlier Part 1 users table.
-- If the is_active column already exists, skip the ALTER statement.
ALTER TABLE users
  ADD COLUMN is_active TINYINT(1) NOT NULL DEFAULT 1;

-- Then run the full database.sql script to create courses, enrollments and attendance.
