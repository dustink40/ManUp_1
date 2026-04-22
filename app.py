from flask import Flask, render_template, request, redirect, url_for, flash
import sqlite3
import datetime
from collections import defaultdict
from flask import make_response
import os

try:
    from weasyprint import HTML as WeasyHTML
    WEASYPRINT_AVAILABLE = True
except ImportError:
    WeasyHTML = None
    WEASYPRINT_AVAILABLE = False
from dotenv import load_dotenv
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev_key')

# Custom Middleware to handle Caddy's X-Forwarded-Prefix
class ReverseProxied(object):
    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
         # Caddy sends X-Forwarded-Prefix: /manup
        script_name = environ.get('HTTP_X_FORWARDED_PREFIX', '')
        if script_name:
            environ['SCRIPT_NAME'] = script_name
        
        # Caddy sends X-Forwarded-Proto: https
        scheme = environ.get('HTTP_X_FORWARDED_PROTO', '')
        if scheme:
            environ['wsgi.url_scheme'] = scheme
            
        return self.app(environ, start_response)

app.wsgi_app = ReverseProxied(app.wsgi_app)

# PDF Configuration handled by WeasyPrint (no external binary needed)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

class User(UserMixin):
    def __init__(self, id, username, email):
        self.id = id
        self.username = username
        self.email = email

@login_manager.user_loader
def load_user(user_id):
    conn = get_db_connection()
    user = conn.execute('SELECT * FROM users WHERE id = ?', (user_id,)).fetchone()
    conn.close()
    if user:
        return User(id=user['id'], username=user['username'], email=user['email'])
    return None

def get_db_connection():
    conn = sqlite3.connect('Manup.db', timeout=5)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Create tables and columns needed for multi-user auth if they don't exist."""
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                email TEXT NOT NULL,
                password_hash TEXT NOT NULL
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS walkthroughs (
                walkthrough_id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS walkthrough_areas (
                area_id INTEGER PRIMARY KEY AUTOINCREMENT,
                walkthrough_id INTEGER NOT NULL,
                name TEXT NOT NULL
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS walkthrough_findings (
                finding_id INTEGER PRIMARY KEY AUTOINCREMENT,
                area_id INTEGER NOT NULL,
                problem_text TEXT NOT NULL,
                notes TEXT,
                description TEXT,
                status TEXT
            )
        ''')
        cur.execute('''
            CREATE TABLE IF NOT EXISTS finding_images (
                finding_id INTEGER NOT NULL,
                filename TEXT NOT NULL
            )
        ''')
        for table in ('bids', 'jobs', 'completed_jobs'):
            try:
                cur.execute(f'ALTER TABLE {table} ADD COLUMN user_id INTEGER')
            except sqlite3.OperationalError:
                pass  # Column already exists
        conn.commit()
    finally:
        conn.close()

# Run migrations on app load (creates users, walkthrough tables, adds user_id if needed)
init_db()

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        
        conn = get_db_connection()
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()
        
        if user and check_password_hash(user['password_hash'], password):
            user_obj = User(id=user['id'], username=user['username'], email=user['email'])
            login_user(user_obj)
            return redirect(url_for('home'))
        else:
            flash('Invalid username or password', 'error')
            
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form['username']
        email = request.form['email']
        password = request.form['password']
        
        conn = get_db_connection()
        try:
            password_hash = generate_password_hash(password)
            conn.execute('INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)',
                         (username, email, password_hash))
            conn.commit()
            flash('Registration successful! Please login.')
            return redirect(url_for('login'))
        except sqlite3.IntegrityError:
            flash('Username already exists.', 'error')
        finally:
            conn.close()
            
    return render_template('register.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

@app.route('/')
@login_required
def home():
    return render_template('home.html', user=current_user)


@app.route('/create_bid')
@login_required
def create_bid():
    return render_template('create_bid.html') 

@app.route('/view_bid/<int:bid_id>')
@login_required
def view_bid(bid_id):
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute('SELECT * FROM bids WHERE bid_id = ? AND user_id = ?', (bid_id, current_user.id))
    bid_info = cur.fetchone()

    if not bid_info:
        conn.close()
        flash('Bid not found', 'error')
        return redirect(url_for('view_bids'))
    
    cur.execute('SELECT * FROM bid_items WHERE bid_id = ?', (bid_id,))
    bid_items = cur.fetchall()

    cur.execute('SELECT * FROM labor_items WHERE bid_id = ?', (bid_id,))
    labor_items = cur.fetchall()

    conn.close()

    bid_info = dict(bid_info) if bid_info else None
    bid_items = [dict(item) for item in bid_items] if bid_items else []
    labor_items = [dict(item) for item in labor_items] if labor_items else []

    return render_template('view_bid.html', bid_id=bid_id, bid=bid_info, bid_items=bid_items, labor_items=labor_items)



@app.route('/submit_estimate', methods=['POST'])
@login_required
def submit_estimate():
    
    conn = get_db_connection()
    cur = conn.cursor()

    try:

        app.logger.debug(f"Form data: {request.form}")
        date = request.form['date']
        estimate_number = request.form['estimate_number']
        prepared_by = request.form['prepared_by']
        customer = request.form['customer']
        address = request.form['address']
        email = request.form['email']
        phone = request.form['phone']
        projected_start_date = request.form['projected_start_date']
        projected_end_date = request.form['projected_end_date']
        estimated_hours_days = request.form['estimated_hours_days']
        notes = request.form['notes']
        material_total = request.form.get('material_total', 0)
        labor_total = request.form.get('labor_total', 0)
        other = request.form.get('other', 0)
        grand_total = request.form.get('grand_total', 0)
        app.logger.debug(f"Inserting bid with estimate_number: {estimate_number}, prepared_by: {prepared_by}")
        cur.execute('INSERT INTO bids (user_id, date, estimate_number, prepared_by, customer, address, email, phone, projected_start_date, projected_end_date, estimated_hours_days, notes, material_total, labor_total, other, grand_total) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                (current_user.id, date, estimate_number, prepared_by, customer, address, email, phone, projected_start_date, projected_end_date, estimated_hours_days, notes, material_total, labor_total, other, grand_total))
        bid_id = cur.lastrowid

    # Process bid items
        descriptions = request.form.getlist('description[]')
        quantities = request.form.getlist('quantity[]')
        prices = request.form.getlist('price[]')
        amounts = request.form.getlist('amount[]')

        for description, quantity, price, amount in zip(descriptions, quantities, prices, amounts):
            cur.execute('INSERT INTO bid_items (bid_id, description, quantity, price, amount) VALUES (?, ?, ?, ?, ?)',
                        (bid_id, description, quantity, price, amount))
        
        tasks = request.form.getlist('task[]')
        labor_prices = request.form.getlist('labor_price[]')
        hours = request.form.getlist('hours')
        labor_totals = request.form.getlist('labor_total[]')

        app.logger.debug(f"Tasks: {tasks}")
        app.logger.debug(f"Labor Prices: {labor_prices}")
        app.logger.debug(f"Hours: {hours}")
        app.logger.debug(f"Labor Totals: {labor_totals}")


        for task, labor_price, hours, labor_total in zip(tasks, labor_prices, hours, labor_totals):
            cur.execute('INSERT INTO labor_items (bid_id, task, labor_price, hours, labor_total) VALUES (?, ?, ?, ?, ?)',
                        (bid_id, task, labor_price, hours, labor_total))
    
    # Move the conn.close() outside of the loop to close the connection after all items are inserted.
        conn.commit()
    except Exception as e:
        conn.rollback()
        flash(f'Error submitting bid: {e}', 'error')
    finally:
        conn.close()

    flash('Bid submitted successfully!')
    return redirect(url_for('view_bids'))


@app.route('/view_bids')
@login_required
def view_bids():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('SELECT * FROM bids WHERE user_id = ?', (current_user.id,))  # Adjust SQL query as needed
    bids = cur.fetchall()
    conn.close()
    return render_template('view_bids.html', bids=bids)

@app.route('/delete_bid/<int:bid_id>', methods=['POST'])
@login_required
def delete_bid(bid_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('DELETE FROM bids WHERE bid_id = ? AND user_id = ?', (bid_id, current_user.id))
    conn.commit()
    conn.close()

    flash('Bid deleted successfully!')
    return redirect(url_for('view_bids'))

@app.route('/add_job', methods=['GET', 'POST'])
@app.route('/add/<int:job_id>', methods=['GET', 'POST'])
@login_required
def add_job(job_id=None):
    job = None
    type_ids = []
    if  job_id:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT * FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id))
        job = cur.fetchone()
        conn.close()
        if not job:
            return "Job not found", 404
        job = dict(job)

    if request.method == 'POST':
        job_name = request.form['job_name']
        address = request.form['address']
        price = request.form['price']
        projected_start_date = request.form['projected_start_date']
        projected_end_date = request.form['projected_end_date']
        type_id = request.form['type_id']
        customer_name = request.form['customer_name']
        customer_phone_number = request.form['customer_phone_number']
        customer_address = request.form['customer_address']
        email = request.form['email']
        job_details = request.form['job_details']
        status = request.form['status']
        type_ids = request.form.getlist('type_id')
        date = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


        conn = get_db_connection()
        cur = conn.cursor()
        type_ids = type_ids or [type_id]  # Use single type_id if getlist is empty
        for tid in type_ids:
            cur.execute('INSERT INTO jobs (user_id, job_name, address, price, projected_start_date, projected_end_date, type_id, customer_name, customer_phone_number, customer_address, email, job_details, status, date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
                        (current_user.id, job_name, address, price, projected_start_date, projected_end_date, tid, customer_name, customer_phone_number, customer_address, email, job_details, status, date))
        conn.commit()
        conn.close()
        return redirect(url_for('view_jobs'))
    else:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute('SELECT type_id, type_name FROM job_types')
        job_types = cur.fetchall()
        conn.close()
        return render_template('add_job.html', job_types=job_types)
    
@app.route('/view_jobs')
@login_required
def view_jobs():
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('SELECT * FROM jobs WHERE user_id = ?', (current_user.id,))
    jobs = [dict(row) for row in cur.fetchall()]

    cur.execute('SELECT type_id, type_name FROM job_types')
    job_types = cur.fetchall()

    conn.close()
    return render_template('view_jobs.html', jobs=jobs, job_types=job_types)

@app.route('/add_instructions', methods=['POST'])
@login_required
def add_instructions():
    if request.method == 'POST':
        type_id = request.form['type_id']
        instructions = request.form['instructions']

        conn = get_db_connection()
        cur = conn.cursor()

        cur.execute('SELECT * FROM job_instructions WHERE type_id = ?', (type_id,))
        existing_instructions = cur.fetchone()

        if existing_instructions:
            cur.execute('UPDATE job_instructions SET instructions = ? WHERE type_id = ?', (instructions, type_id))
        else:
            cur.execute('INSERT INTO job_instructions (type_id, instructions) VALUES (?, ?)', (type_id, instructions))
        conn.commit()
        conn.close()
        return redirect(url_for('view_jobs'))
    else:
        return "Method not allowed", 405
    

@app.route('/job/<int:job_id>')
@login_required
def job_details(job_id):
    conn = get_db_connection()
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()


    cur.execute('''
        SELECT j.*, jt.type_name FROM jobs j
        LEFT JOIN job_types jt ON j.type_id = jt.type_id
        WHERE j.job_id = ? AND j.user_id = ?''', (job_id, current_user.id))
    
    
    job = cur.fetchone()
    if job is None:
        return "Job not found", 404 
    
    if isinstance(job['price'], float):
        job_price = job['price']

    else:
        job_price = str(job['price']).replace('$', '').replace(',', '')
    if '?' in str(job_price):
        job_price = 0.0
    else:
        job_price = float(job_price)

    job_dict = dict(job)
    job_dict['price'] = job_price

    cur.execute('SELECT * FROM job_types WHERE type_id = ?', (job['type_id'],))
    type_id = cur.fetchall()
    cur.execute('SELECT tool_name FROM job_tools WHERE type_id = ?', (job['type_id'],))
    tools = cur.fetchall()

    cur.execute('SELECT * FROM job_instructions WHERE type_id = ?', (job['type_id'],))
    instructions = cur.fetchall()

    instructions_text = None
    if instructions:
        instructions_text = instructions[0]['instructions']

    conn.close()
    return render_template('job_details.html', job=job_dict, tools=tools, instructions=instructions_text, job_types=type_id)

@app.route('/edit/<int:job_id>', methods=['GET'])
@login_required
def edit_job(job_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('SELECT * FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id))
    job = cur.fetchone()

    if job is None:
        conn.close()
        return "Job not found", 404
    
    cur.execute('SELECT type_id, type_name FROM job_types')
    job_types = cur.fetchall()
    conn.close()

    return render_template('edit_job.html', job=job, job_types=job_types)

@app.route('/delete_job/<int:job_id>', methods=['POST'])
@login_required
def delete_job(job_id):
    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('DELETE FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id))
    conn.commit()
    conn.close()

    flash('Job deleted successfully!')
    return redirect(url_for('view_jobs'))

@app.route('/update/<int:job_id>', methods=['POST'])
@login_required
def update_job(job_id):
    job_name = request.form['job_name']
    address = request.form['address']
    price = request.form['price']
    projected_start_date = request.form['projected_start_date']
    projected_end_date = request.form['projected_end_date']
    type_id = request.form['type_id']
    customer_name = request.form['customer_name']
    customer_phone_number = request.form['customer_phone_number']
    customer_address = request.form['customer_address']
    email = request.form['email']
    job_details = request.form['job_details']
    status = request.form['status']

    conn = get_db_connection()
    cur = conn.cursor()
    cur.execute('''
                UPDATE jobs SET job_name = ?, address = ?, price = ?, projected_start_date = ?, projected_end_date = ?, type_id = ?, customer_name = ?, customer_phone_number = ?, customer_address = ?, email = ?, job_details = ?, status = ? WHERE job_id = ? AND user_id = ?''',
                (job_name, address, price, projected_start_date, projected_end_date, type_id, customer_name, customer_phone_number, customer_address, email, job_details, status, job_id, current_user.id))
    conn.commit()
    conn.close()
    

    return redirect(url_for('view_jobs'))

@app.route('/job/<int:job_id>/complete', methods=['POST'])
@login_required
def mark_job_as_complete(job_id):
    try:
        print(f"Marking job {job_id} as complete...")

        conn = get_db_connection()
        cur = conn.cursor()

        # Update the status to 'Completed'
        cur.execute('UPDATE jobs SET status = "Completed" WHERE job_id = ? AND user_id = ?', (job_id, current_user.id))
        update_result = cur.rowcount
        print(f"Updated {update_result} rows to status 'Completed'")

        # Fetch the job details
        cur.execute('SELECT * FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id))
        job_data = cur.fetchone()

        if job_data:
        # Insert into completed_jobs table
            cur.execute('''INSERT INTO completed_jobs (user_id, job_id, job_name, address, price, projected_start_date, projected_end_date, type_id, status, customer_name, 
                    customer_phone_number, customer_address, email, job_details)
                     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                    (current_user.id, job_data['job_id'], job_data['job_name'], job_data['address'], job_data['price'], job_data['projected_start_date'], job_data['projected_end_date'], job_data['type_id'],
                     job_data['status'], job_data['customer_name'], job_data['customer_phone_number'], 
                     job_data['customer_address'], job_data['email'], job_data['job_details']))

        # Delete FROM jobs table
            cur.execute('DELETE FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id))
            delete_result = cur.rowcount
            print(f"Deleted {delete_result} rows FROM jobs")
        
            conn.commit()
            flash('Job marked as completed and moved to completed jobs.', 'success')
        else:
            flash('Job not found or already completed.', 'error')

        conn.close()
        return redirect(url_for('view_jobs'))
    except Exception as e:
        print(f"An error occurred: {e}")
        flash(f"An error occurred while marking job as complete: {e}", 'error')
        return redirect(url_for('view_jobs'))




@app.route('/completed_jobs')
@login_required
def completed_jobs():
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute('SELECT * FROM completed_jobs WHERE user_id = ?', (current_user.id,))
    completed_jobs = [dict(row) for row in cur.fetchall()]

    for job in completed_jobs:
        if 'price' in job and job['price'] is not None:
            try:
                if isinstance(job['price'], str):
                    price_str = str(job['price']).replace('$', '').replace(',', '')
                    job['price'] = float(price_str)
            except (ValueError, TypeError):
                job['price'] = 0.0


    conn.close()

    
    return render_template('completed_jobs.html', jobs = completed_jobs)

@app.route('/download_bid_pdf/<int:bid_id>')
@login_required
def download_bid_pdf(bid_id):
    if not WEASYPRINT_AVAILABLE:
        flash('PDF export requires WeasyPrint. Install with: pip install weasyprint', 'error')
        return redirect(url_for('view_bids'))
    conn = get_db_connection()
    cur = conn.cursor()

    cur.execute('SELECT * FROM bids WHERE bid_id = ? AND user_id = ?', (bid_id, current_user.id))
    bid_info = cur.fetchone()

    if not bid_info:
        conn.close()
        flash('Bid not found', 'error')
        return redirect(url_for('view_bids'))
    
    cur.execute('SELECT * FROM bid_items WHERE bid_id = ?', (bid_id,))
    bid_items = cur.fetchall()

    cur.execute('SELECT * FROM labor_items WHERE bid_id = ?', (bid_id,))
    labor_items = cur.fetchall()

    conn.close()

    html_content = render_template('bid_pdf_template.html', bid=bid_info, bid_items=bid_items, labor_items=labor_items)
    pdf = WeasyHTML(string=html_content).write_pdf()

    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename=bid_{bid_id}.pdf'
    return response

@app.route('/download_job_pdf/<int:job_id>')
@login_required
def download_job_pdf(job_id):
    if not WEASYPRINT_AVAILABLE:
        flash('PDF export requires WeasyPrint. Install with: pip install weasyprint', 'error')
        return redirect(url_for('view_jobs'))
    conn = get_db_connection()
    cur = conn.cursor()

    # Fetch job information
    cur.execute('SELECT * FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id))
    job_info = cur.fetchone()
    
    if not job_info:
        conn.close()
        flash('Job not found', 'error')
        return redirect(url_for('view_jobs'))
    
    # Fetch job types
    cur.execute('SELECT * FROM job_types')
    job_types = cur.fetchall()

    # Fetch tools for the job based on type_id
    cur.execute('SELECT tool_name FROM job_tools WHERE type_id = ?', (job_info['type_id'],))
    tools = cur.fetchall()

    # Fetch instructions for the job based on type_id
    cur.execute('SELECT instructions FROM job_instructions WHERE type_id = ?', (job_info['type_id'],))
    instructions = cur.fetchone()

    conn.close()

    # Convert to the appropriate data structures for template rendering
    job_info = dict(job_info)
    job_types = [dict(row) for row in job_types]
    tools = [dict(row) for row in tools]
    instructions = instructions['instructions'] if instructions else None

    # Render the HTML template
    html_content = render_template('job_pdf_template.html', job=job_info, job_types=job_types, tools=tools, instructions=instructions)
    pdf = WeasyHTML(string=html_content).write_pdf()

    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename=job_{job_id}.pdf'
    return response

@app.route("/job/<int:job_id>/walkthrough")
@login_required
def walkthrough_entry(job_id):
    conn = get_db_connection()

    # Check ownership
    job_check = conn.execute('SELECT job_id FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id)).fetchone()
    if not job_check:
        conn.close()
        return "Job not found", 404

    walkthrough = conn.execute(
        "SELECT walkthrough_id FROM walkthroughs WHERE job_id = ?",
        (job_id,)
    ).fetchone()

    if walkthrough is None:
        conn.execute(
            "INSERT INTO walkthroughs (job_id) VALUES (?)",
            (job_id,)
        )
        conn.commit()

    conn.close()
    return redirect(url_for("walkthrough_add_findings", job_id=job_id))

@app.route("/job/<int:job_id>/walkthrough/add", methods=["GET", "POST"])
@login_required
def walkthrough_add_findings(job_id):
    conn = get_db_connection()
    cur = conn.cursor()

    # Check ownership
    job_check = cur.execute('SELECT job_id FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id)).fetchone()
    if not job_check:
        conn.close()
        return "Job not found", 404

    # Fetch or create walkthrough
    walkthrough = cur.execute(
        "SELECT walkthrough_id FROM walkthroughs WHERE job_id = ?",
        (job_id,)
    ).fetchone()

    if walkthrough is None:
        cur.execute(
            "INSERT INTO walkthroughs (job_id) VALUES (?)",
            (job_id,)
        )
        conn.commit()

        walkthrough_id = cur.lastrowid
    else:
        walkthrough_id = walkthrough["walkthrough_id"]

    # PROCESS POST REQUESTS
    if request.method == "POST":

        # ADD AREA
        if "new_area" in request.form:
            new_area = request.form["new_area"].strip()

            if new_area:
                cur.execute(
                    "INSERT INTO walkthrough_areas (walkthrough_id, name) VALUES (?, ?)",
                    (walkthrough_id, new_area)
                )
                conn.commit()

        # ADD FINDING
        elif "problem_text" in request.form:
            area_id = request.form["area_id"]
            problem_text = request.form["problem_text"]
            notes = request.form.get("notes")

            # Insert finding
            cur.execute("""
                INSERT INTO walkthrough_findings (area_id, problem_text, notes)
                VALUES (?, ?, ?)
            """, (area_id, problem_text, notes))
            conn.commit()

            finding_id = cur.lastrowid

            # Handle multiple images
            if "images" in request.files:
                files = request.files.getlist("images")

                upload_folder = os.path.join("static", "uploads")
                os.makedirs(upload_folder, exist_ok=True)

                for file in files:
                    if file and file.filename:

                        filename = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_") + file.filename
                        save_path = os.path.join(upload_folder, filename)

                        file.save(save_path)

                        cur.execute("""
                            INSERT INTO finding_images (finding_id, filename)
                            VALUES (?, ?)
                        """, (finding_id, filename))
                conn.commit()

    # FETCH EVERYTHING FOR RENDERING

    areas = cur.execute("""
        SELECT * FROM walkthrough_areas
        WHERE walkthrough_id = ?
    """, (walkthrough_id,)).fetchall()

    findings = {}
    for area in areas:
        findings[area["area_id"]] = cur.execute("""
            SELECT f.*, i.filename
            FROM walkthrough_findings f
            LEFT JOIN finding_images i ON f.finding_id = i.finding_id
            WHERE f.area_id = ?
        """, (area["area_id"],)).fetchall()

    job = cur.execute(
        "SELECT * FROM jobs WHERE job_id = ?",
        (job_id,)
    ).fetchone()

    conn.close()

    return render_template(
        "walkthrough/add_findings.html",
        job=job,
        areas=areas,
        findings=findings
    )


@app.route("/job/<int:job_id>/walkthrough/review", methods=["GET", "POST"])
@login_required
def walkthrough_review(job_id):
    conn = get_db_connection()

    # Check ownership
    job_check = conn.execute('SELECT job_id FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id)).fetchone()
    if not job_check:
        conn.close()
        return "Job not found", 404

    walkthrough = conn.execute(
        "SELECT walkthrough_id FROM walkthroughs WHERE job_id = ?",
        (job_id,)
    ).fetchone()

    walkthrough_id = walkthrough["walkthrough_id"]

    if request.method == "POST":
        task_ids = request.form.getlist("task_ids[]")

        for task_id in task_ids:
            conn.execute("""
                UPDATE walkthrough_findings
                SET description = ?, status = ?
                WHERE finding_id = ?
            """, (
                request.form.get(f"description_{task_id}"),
                request.form.get(f"status_{task_id}"),
                task_id
            ))
        conn.commit()

    tasks = conn.execute("""
        SELECT f.*, a.name AS category_name, i.filename
        FROM walkthrough_findings f
        JOIN walkthrough_areas a ON f.area_id = a.area_id
        LEFT JOIN finding_images i ON f.finding_id = i.finding_id
        WHERE a.walkthrough_id = ?
    """, (walkthrough_id,)).fetchall()

    job = conn.execute(
        "SELECT * FROM jobs WHERE job_id = ?",
        (job_id,)
    ).fetchone()

    conn.close()

    return render_template(
        "walkthrough/review.html",
        job=job,
        tasks=tasks
    )

@app.route("/walkthrough/<int:job_id>/pdf")
@login_required
def walkthrough_report_pdf(job_id):
    if not WEASYPRINT_AVAILABLE:
        flash('PDF export requires WeasyPrint. Install with: pip install weasyprint', 'error')
        return redirect(url_for('job_details', job_id=job_id))
    conn = get_db_connection()
    
    # Job
    job = conn.execute("SELECT * FROM jobs WHERE job_id = ? AND user_id = ?", (job_id, current_user.id)).fetchone()
    if not job:
        conn.close()
        return "Job not found", 404
    
    # Areas
    areas = conn.execute("""
        SELECT * FROM walkthrough_areas WHERE walkthrough_id = (SELECT walkthrough_id FROM walkthroughs WHERE job_id = ?)
    """, (job_id,)).fetchall()

    problems = {}

    for area in areas:
        rows = conn.execute("""
            SELECT f.*, i.filename
            FROM walkthrough_findings f
            LEFT JOIN finding_images i ON f.finding_id = i.finding_id
            WHERE f.area_id = ?
        """, (area["area_id"],)).fetchall()

        # Attach absolute paths for images
        out = []
        for r in rows:
            abs_path = os.path.abspath(os.path.join("static/uploads", r["filename"])) if r["filename"] else None
            out.append({
                "problem_text": r["problem_text"],
                "notes": r["notes"],
                "filename": r["filename"],
                "abs_path": abs_path
            })

        problems[area["area_id"]] = out

    html = render_template(
        "walkthrough/report_pdf.html",
        job=job,
        categories=areas,
        problems=problems,
        base_path=os.getcwd()
    )
    
    
    # Generate PDF with WeasyPrint
    pdf_data = WeasyHTML(string=html, base_url=os.getcwd()).write_pdf()

    # IMPORTANT: correct headers
    response = make_response(pdf_data)
    response.headers["Content-Type"] = "application/pdf"
    response.headers["Content-Disposition"] = f"attachment; filename=walkthrough_{job_id}.pdf"
    return response



@app.route("/job/<int:job_id>/walkthrough/work-order/pdf")
@login_required
def walkthrough_work_order_pdf(job_id):
    if not WEASYPRINT_AVAILABLE:
        flash('PDF export requires WeasyPrint. Install with: pip install weasyprint', 'error')
        return redirect(url_for('job_details', job_id=job_id))
    conn = get_db_connection()

    # Check ownership
    job_check = conn.execute('SELECT job_id FROM jobs WHERE job_id = ? AND user_id = ?', (job_id, current_user.id)).fetchone()
    if not job_check:
        conn.close()
        return "Job not found", 404

    tasks = conn.execute("""
        SELECT f.*, a.name AS category_name
        FROM walkthrough_findings f
        JOIN walkthrough_areas a ON f.area_id = a.area_id
        WHERE a.walkthrough_id = (
            SELECT walkthrough_id FROM walkthroughs WHERE job_id = ?
        )
    """, (job_id,)).fetchall()

    job = conn.execute(
        "SELECT * FROM jobs WHERE job_id = ?",
        (job_id,)
    ).fetchone()

    conn.close()

    html = render_template(
        "walkthrough/work_order_pdf.html",
        job=job,
        tasks=tasks
    )

    pdf = WeasyHTML(string=html).write_pdf()

    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'inline; filename=walkthrough_report_{job_id}.pdf'
    return response

@app.route("/finding/<int:finding_id>/delete", methods=["POST"])
@login_required
def delete_finding(finding_id):
    conn = get_db_connection()
    cur = conn.cursor()

    # Verify ownership
    owner_check = cur.execute('''
        SELECT f.finding_id 
        FROM walkthrough_findings f
        JOIN walkthrough_areas wa ON f.area_id = wa.area_id
        JOIN walkthroughs w ON wa.walkthrough_id = w.walkthrough_id
        JOIN jobs j ON w.job_id = j.job_id
        WHERE f.finding_id = ? AND j.user_id = ?
    ''', (finding_id, current_user.id)).fetchone()

    if not owner_check:
        conn.close()
        flash("Access denied.", "error")
        return redirect(request.referrer or url_for("home"))

    # Delete the finding
    cur.execute(
        "DELETE FROM walkthrough_findings WHERE finding_id = ?",
        (finding_id,)
    )
    conn.commit()
    conn.close()

    flash("Finding deleted.", "success")

    # Redirect back to previous page
    return redirect(request.referrer or url_for("home"))



if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5002))
    app.run(host='0.0.0.0', port=port, debug=False)