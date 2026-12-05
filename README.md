# Smart Roster Management System

A Django-based web application designed to simplify employee roster planning, workforce allocation, availability management, and roster validation.

## 🌐 Live Demo

[Smart Roster Management System](https://smart-roster-management-system-q669.onrender.com)

## 📌 Project Overview

The Smart Roster Management System helps organizations manage employee scheduling and workforce allocation efficiently.

It provides tools to generate monthly rosters, manage employee availability, track leaves and weekly offs, validate scheduling rules, and monitor roster changes.

## ✨ Key Features

- **Employee Management:** Manage employees and their organizational details.
- **Organization Management:** Manage brands, pods, and workforce allocation.
- **Roster Generation:** Generate monthly employee rosters.
- **Availability Management:** Manage employee availability, leaves, and weekly offs.
- **Roster Validation:** Identify scheduling conflicts and rule violations.
- **Holiday Management:** Maintain holiday records.
- **Comp-Off Management:** Manage compensatory off rules and credits.
- **Change Impact Analysis:** Preview the impact of roster changes.
- **Roster Publishing:** Publish finalized employee schedules.
- **CSV Export:** Export roster information.
- **Audit Logs:** Track important system activities.

## 🛠️ Technologies Used

| Category | Technology |
|---|---|
| Backend | Python, Django |
| Frontend | HTML, CSS, JavaScript |
| Database | PostgreSQL, SQLite |
| Deployment | Render |
| Version Control | Git, GitHub |

## ⚙️ Local Installation

### 1. Clone the Repository

```bash
git clone https://github.com/Shitalkachare21/smart-roster-management-system.git
```

### 2. Navigate to Project Directory

```bash
cd smart-roster-management-system
```

### 3. Create Virtual Environment

```bash
python -m venv venv
```

### 4. Activate Virtual Environment

Windows:

```bash
venv\Scripts\activate
```

### 5. Install Dependencies

```bash
pip install -r requirements.txt
```

### 6. Apply Migrations

```bash
python manage.py migrate
```

### 7. Load Demo Data

```bash
python manage.py bootstrap_demo
```

### 8. Run Development Server

```bash
python manage.py runserver
```

Open your browser:

```text
http://127.0.0.1:8000/
```

## ☁️ Deployment

The application is deployed on Render using:

- Django WSGI with Gunicorn
- PostgreSQL database
- WhiteNoise for static files
- Environment variables for deployment configuration
- Automated database migrations during build

## 📂 GitHub Repository

[View Source Code on GitHub](https://github.com/Shitalkachare21/smart-roster-management-system)

## 👩‍💻 Developer

**Shital Kachare**

GitHub: [Shitalkachare21](https://github.com/Shitalkachare21)

---

*Developed as a workforce management project to simplify employee scheduling, roster generation, and operational planning.*
