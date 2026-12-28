USE attendance_db;

CREATE TABLE IF NOT EXISTS excuse_notes (
    id INT AUTO_INCREMENT PRIMARY KEY,
    student_id INT NOT NULL,
    course_id INT NOT NULL,
    absence_date DATE NOT NULL,
    reason VARCHAR(255) NOT NULL,
    stored_name VARCHAR(100) NOT NULL,
    original_name VARCHAR(255) NOT NULL,
    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_note_student FOREIGN KEY (student_id)
      REFERENCES users(id) ON DELETE CASCADE,
    CONSTRAINT fk_note_course FOREIGN KEY (course_id)
      REFERENCES courses(id) ON DELETE CASCADE
);
