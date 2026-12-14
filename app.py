# pyright: reportMissingImports=false
import os
from flask import Flask, render_template, request, redirect, url_for, session, flash  # type: ignore[reportMissingImports]
import sqlite3
from datetime import datetime
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = 'tajny_klucz_projektu_wypozyczalnia'
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'car_rental.db')

def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def odswiez_statusy(conn):
    for kolumna in [
        "ALTER TABLE cars ADD COLUMN horsepower INTEGER DEFAULT 150",
        "ALTER TABLE cars ADD COLUMN transmission TEXT DEFAULT 'Manualna'",
        "ALTER TABLE cars ADD COLUMN fuel_type TEXT DEFAULT 'Benzyna'"
    ]:
        try:
            conn.execute(kolumna)
            conn.commit()
        except sqlite3.OperationalError:
            pass

    # Automatyczne zahaszowanie starych haseł (plain-text), jeśli jeszcze istnieją w bazie
    uzytkownicy = conn.execute("SELECT id, password FROM users").fetchall()
    zaktualizowano_hasla = False
    for u in uzytkownicy:
        pwd = u['password'] or ''
        if not (pwd.startswith('scrypt:') or pwd.startswith('pbkdf2:')):
            conn.execute("UPDATE users SET password = ? WHERE id = ?", (generate_password_hash(pwd), u['id']))
            zaktualizowano_hasla = True
    if zaktualizowano_hasla:
        conn.commit()

    dzis = datetime.now().strftime('%Y-%m-%d')
    przeterminowane = conn.execute('''
        SELECT id, car_id FROM reservations
        WHERE end_date < ? AND COALESCE(status, 'oczekująca') NOT IN ('zakończona', 'anulowana')
    ''', (dzis,)).fetchall()

    for rez in przeterminowane:
        conn.execute("UPDATE reservations SET status = 'zakończona' WHERE id = ?", (rez['id'],))
        conn.execute("UPDATE cars SET status = 'available' WHERE id = ?", (rez['car_id'],))

    if przeterminowane:
        conn.commit()

@app.route('/')
def strona_glowna():
    conn = get_db_connection()
    odswiez_statusy(conn)
    auta = conn.execute(
        "SELECT id, brand, model, year, price_per_day, image_url, status, horsepower, transmission, fuel_type FROM cars WHERE status != 'service'"
    ).fetchall()
    conn.close()
    return render_template('index.html', auta=auta)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        name = request.form['name']
        email = request.form['email']
        password = request.form['password']
        conn = get_db_connection()
        user = conn.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if user:
            flash('Użytkownik o takim adresie e-mail już istnieje!', 'danger')
            conn.close()
            return redirect(url_for('register'))

        zahaszowane_haslo = generate_password_hash(password)
        conn.execute("INSERT INTO users (name, email, password) VALUES (?, ?, ?)", (name, email, zahaszowane_haslo))
        conn.commit()
        conn.close()
        flash('Konto zostało pomyślnie utworzone! Możesz się zalogować.', 'success')
        return redirect(url_for('login_page'))
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login_page():
    if request.method == 'POST':
        email = request.form['email']
        password = request.form['password']
        conn = get_db_connection()
        odswiez_statusy(conn)
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        conn.close()
        if user and check_password_hash(user['password'], password):
            session['user_id'] = user['id']
            session['user_name'] = user['name']
            session['user_role'] = user['role']
            session['role'] = user['role']
            if user['email'] == 'admin@gmail.com':
                session['role'] = 'admin'
            flash(f"Zalogowano pomyślnie. Witaj {user['name']}!", 'success')
            return redirect(url_for('strona_glowna'))
        else:
            flash('Błędny e-mail lub hasło. Spróbuj ponownie.', 'danger')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('Zostałeś pomyślnie wylogowany.', 'info')
    return redirect(url_for('strona_glowna'))

@app.route('/rent/<int:car_id>', methods=['GET', 'POST'])
def rent_car(car_id):
    if 'user_id' not in session:
        flash('Musisz być zalogowany, aby wypożyczyć samochód.', 'warning')
        return redirect(url_for('login_page'))
        
    conn = get_db_connection()
    odswiez_statusy(conn)
    car = conn.execute("SELECT * FROM cars WHERE id = ?", (car_id,)).fetchone()
    if not car or car['status'] == 'service':
        conn.close()
        flash('Wybrany samochód jest obecnie niedostępny.', 'danger')
        return redirect(url_for('strona_glowna'))

    zajete_terminy = conn.execute('''
        SELECT start_date, end_date FROM reservations
        WHERE car_id = ?
          AND COALESCE(status, 'oczekująca') NOT IN ('anulowana', 'zakończona')
          AND end_date >= date('now')
        ORDER BY start_date ASC
    ''', (car_id,)).fetchall()
    
    if request.method == 'POST':
        start_date_str = request.form['start_date']
        end_date_str = request.form['end_date']
        
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d')
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d')
        dni = (end_date - start_date).days
        
        if start_date.date() < datetime.now().date():
            flash('Data wypożyczenia nie może być z przeszłości!', 'danger')
            conn.close()
            return redirect(url_for('rent_car', car_id=car_id))

        if dni <= 0:
            flash('Data zwrotu musi być późniejsza niż data wypożyczenia!', 'danger')
            conn.close()
            return redirect(url_for('rent_car', car_id=car_id))

        kolizja = conn.execute('''
            SELECT id FROM reservations
            WHERE car_id = ?
              AND COALESCE(status, 'oczekująca') NOT IN ('anulowana', 'zakończona')
              AND start_date < ? AND end_date > ?
        ''', (car_id, end_date_str, start_date_str)).fetchone()

        if kolizja:
            flash('Ten samochód jest już zarezerwowany w wybranym terminie! Wybierz inne daty.', 'danger')
            conn.close()
            return redirect(url_for('rent_car', car_id=car_id))
            
        total_price = dni * car['price_per_day']
        conn.execute(
            "INSERT INTO reservations (user_id, car_id, start_date, end_date, total_price, status) VALUES (?, ?, ?, ?, ?, 'oczekująca')",
            (session['user_id'], car_id, start_date_str, end_date_str, total_price)
        )
        conn.commit()
        conn.close()
        
        flash(f'Pomyślnie zarezerwowano {car["brand"]} {car["model"]}! Całkowity koszt: {total_price:.2f} zł.', 'success')
        return redirect(url_for('strona_glowna'))
        
    conn.close()
    return render_template('rent.html', car=car, zajete_terminy=zajete_terminy)

@app.route('/dashboard')
def dashboard():
    if 'user_id' not in session:
        flash('Musisz być zalogowany, aby zobaczyć swoje rezerwacje.', 'warning')
        return redirect(url_for('login_page'))

    conn = get_db_connection()
    odswiez_statusy(conn)
    try:
        conn.execute("ALTER TABLE reservations ADD COLUMN status TEXT DEFAULT 'oczekująca'")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    if session.get('role') == 'admin':
        wszystkie_auta = conn.execute('SELECT * FROM cars ORDER BY id DESC').fetchall()
        wszystkie_rezerwacje = conn.execute('''
            SELECT r.id, r.start_date, r.end_date, r.total_price, r.status,
                   u.email AS user_email, c.brand, c.model, c.year, c.id AS car_id
            FROM reservations r
            JOIN users u ON r.user_id = u.id
            JOIN cars c ON r.car_id = c.id
            ORDER BY r.id DESC
        ''').fetchall()
        wszyscy_uzytkownicy = conn.execute('SELECT id, name, email, role, password FROM users ORDER BY id ASC').fetchall()
        conn.close()

        calkowity_przychod = sum(
            r['total_price'] for r in wszystkie_rezerwacje
            if (r['status'] or 'oczekująca') != 'anulowana'
        )
        aktywne_rezerwacje = sum(
            1 for r in wszystkie_rezerwacje
            if (r['status'] or 'oczekująca') in ['oczekująca', 'zatwierdzona', 'w trakcie']
        )
        statystyki = {
            'przychod': calkowity_przychod,
            'liczba_aut': len(wszystkie_auta),
            'aktywne_rezerwacje': aktywne_rezerwacje,
            'liczba_uzytkownikow': len(wszyscy_uzytkownicy)
        }

        return render_template(
            'dashboard.html',
            auta=wszystkie_auta,
            rezerwacje=wszystkie_rezerwacje,
            uzytkownicy=wszyscy_uzytkownicy,
            statystyki=statystyki,
            suma_wydatkow=0
        )

    rezerwacje = conn.execute('''
        SELECT r.id, r.start_date, r.end_date, r.total_price, r.status, c.brand, c.model, c.year
        FROM reservations r
        JOIN cars c ON r.car_id = c.id
        WHERE r.user_id = ?
        ORDER BY r.start_date DESC
    ''', (session['user_id'],)).fetchall()
    conn.close()

    suma_wydatkow = sum(r['total_price'] for r in rezerwacje)

    return render_template('dashboard.html', rezerwacje=rezerwacje, suma_wydatkow=suma_wydatkow)

@app.route('/cancel/<int:res_id>', methods=['POST'])
def cancel_reservation(res_id):
    if 'user_id' not in session:
        return redirect(url_for('login_page'))
        
    conn = get_db_connection()
    rez = conn.execute("SELECT car_id FROM reservations WHERE id = ? AND user_id = ?", (res_id, session['user_id'])).fetchone()
    if rez:
        conn.execute("DELETE FROM reservations WHERE id = ? AND user_id = ?", (res_id, session['user_id']))
        conn.execute("UPDATE cars SET status = 'available' WHERE id = ?", (rez['car_id'],))
        conn.commit()
    conn.close()
    
    flash('Rezerwacja została pomyślnie anulowana.', 'info')
    return redirect(url_for('dashboard'))

@app.route('/usun-konto', methods=['POST'])
def usun_wlasne_konto():
    if 'user_id' not in session:
        return redirect(url_for('login_page'))

    if session.get('role') == 'admin':
        flash('Konto administratora nie może zostać usunięte z tego poziomu.', 'danger')
        return redirect(url_for('dashboard'))

    user_id = session['user_id']
    conn = get_db_connection()

    # Zwolnienie aut powiązanych z rezerwacjami usuwanego klienta
    rezerwacje_klienta = conn.execute("SELECT car_id FROM reservations WHERE user_id = ?", (user_id,)).fetchall()
    for r in rezerwacje_klienta:
        conn.execute("UPDATE cars SET status = 'available' WHERE id = ?", (r['car_id'],))

    # Usunięcie rezerwacji i konta użytkownika z bazy
    conn.execute("DELETE FROM reservations WHERE user_id = ?", (user_id,))
    conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
    conn.commit()
    conn.close()

    session.clear()
    flash('Twoje konto oraz powiązane rezerwacje zostały trwale usunięte.', 'info')
    return redirect(url_for('strona_glowna'))

def zapisz_zdjecie(file):
    if file and file.filename != '':
        filename = secure_filename(file.filename)
        upload_folder = os.path.join(BASE_DIR, 'static', 'images')
        os.makedirs(upload_folder, exist_ok=True)
        file.save(os.path.join(upload_folder, filename))
        return url_for('static', filename='images/' + filename)
    return None

@app.route('/admin/dodaj-auto', methods=['POST'])
def admin_dodaj_auto():
    if session.get('role') != 'admin':
        return redirect(url_for('strona_glowna'))

    brand = request.form['brand']
    model = request.form['model']
    year = request.form['year']
    price_per_day = request.form['price_per_day']
    status = request.form.get('status', 'available')
    horsepower = request.form.get('horsepower') or 150
    transmission = request.form.get('transmission', 'Manualna')
    fuel_type = request.form.get('fuel_type', 'Benzyna')

    image_url = zapisz_zdjecie(request.files.get('image_file')) or request.form.get('image_url', '').strip()

    conn = get_db_connection()
    conn.execute(
        'INSERT INTO cars (brand, model, year, price_per_day, status, image_url, horsepower, transmission, fuel_type) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (brand, model, year, price_per_day, status, image_url, horsepower, transmission, fuel_type)
    )
    conn.commit()
    conn.close()
    flash('Dodano nowy samochód!', 'success')
    return redirect(url_for('dashboard'))

@app.route('/admin/edytuj-auto/<int:car_id>', methods=['POST'])
def admin_edytuj_auto(car_id):
    if session.get('role') != 'admin':
        return redirect(url_for('strona_glowna'))

    brand = request.form['brand']
    model = request.form['model']
    year = request.form['year']
    price_per_day = request.form['price_per_day']
    status = request.form['status']
    horsepower = request.form.get('horsepower') or 150
    transmission = request.form.get('transmission', 'Manualna')
    fuel_type = request.form.get('fuel_type', 'Benzyna')

    nowe_zdjecie = zapisz_zdjecie(request.files.get('image_file')) or request.form.get('image_url', '').strip()

    conn = get_db_connection()
    if nowe_zdjecie:
        conn.execute(
            'UPDATE cars SET brand=?, model=?, year=?, price_per_day=?, status=?, image_url=?, horsepower=?, transmission=?, fuel_type=? WHERE id=?',
            (brand, model, year, price_per_day, status, nowe_zdjecie, horsepower, transmission, fuel_type, car_id)
        )
    else:
        conn.execute(
            'UPDATE cars SET brand=?, model=?, year=?, price_per_day=?, status=?, horsepower=?, transmission=?, fuel_type=? WHERE id=?',
            (brand, model, year, price_per_day, status, horsepower, transmission, fuel_type, car_id)
        )
    conn.commit()
    conn.close()
    flash('Zaktualizowano dane samochodu!', 'success')
    return redirect(url_for('dashboard'))

@app.route('/admin/usun-auto/<int:car_id>', methods=['POST'])
def admin_usun_auto(car_id):
    if session.get('role') != 'admin':
        return redirect(url_for('strona_glowna'))

    conn = get_db_connection()
    conn.execute('DELETE FROM cars WHERE id = ?', (car_id,))
    conn.commit()
    conn.close()
    flash('Usunięto samochód z bazy.', 'info')
    return redirect(url_for('dashboard'))

@app.route('/admin/status-rezerwacji/<int:res_id>', methods=['POST'])
def admin_status_rezerwacji(res_id):
    if session.get('role') != 'admin':
        return redirect(url_for('strona_glowna'))

    nowy_status = request.form['status']
    car_id = request.form['car_id']

    conn = get_db_connection()
    conn.execute('UPDATE reservations SET status = ? WHERE id = ?', (nowy_status, res_id))

    if nowy_status in ['zatwierdzona', 'w trakcie']:
        conn.execute("UPDATE cars SET status = 'rented' WHERE id = ?", (car_id,))
    elif nowy_status in ['zakończona', 'anulowana']:
        conn.execute("UPDATE cars SET status = 'available' WHERE id = ?", (car_id,))

    conn.commit()
    conn.close()
    flash('Zmieniono status rezerwacji!', 'success')
    return redirect(url_for('dashboard'))

@app.route('/admin/zmien-role/<int:user_id>', methods=['POST'])
def admin_zmien_role(user_id):
    if session.get('role') != 'admin':
        return redirect(url_for('strona_glowna'))

    if user_id == session.get('user_id'):
        flash('Nie możesz zmienić roli swojemu własnemu kontu!', 'danger')
        return redirect(url_for('dashboard'))

    nowa_rola = request.form.get('role', 'client')
    if nowa_rola not in ['client', 'admin']:
        nowa_rola = 'client'

    conn = get_db_connection()
    conn.execute('UPDATE users SET role = ? WHERE id = ?', (nowa_rola, user_id))
    conn.commit()
    conn.close()
    flash(f'Zaktualizowano uprawnienia użytkownika na: {nowa_rola.upper()}!', 'success')
    return redirect(url_for('dashboard'))

@app.route('/admin/reset-hasla/<int:user_id>', methods=['POST'])
def admin_reset_hasla(user_id):
    if session.get('role') != 'admin':
        return redirect(url_for('strona_glowna'))

    nowe_haslo = request.form['new_password']
    conn = get_db_connection()
    conn.execute('UPDATE users SET password = ? WHERE id = ?', (generate_password_hash(nowe_haslo), user_id))
    conn.commit()
    conn.close()
    flash('Ustawiono nowe zahaszowane hasło dla użytkownika!', 'success')
    return redirect(url_for('dashboard'))

@app.route('/admin/usun-uzytkownika/<int:user_id>', methods=['POST'])
def admin_usun_uzytkownika(user_id):
    if session.get('role') != 'admin':
        return redirect(url_for('strona_glowna'))

    if user_id == session.get('user_id'):
        flash('Nie możesz usunąć swojego własnego konta administratora!', 'danger')
        return redirect(url_for('dashboard'))

    conn = get_db_connection()
    rezerwacje_usera = conn.execute("SELECT car_id FROM reservations WHERE user_id = ?", (user_id,)).fetchall()
    for r in rezerwacje_usera:
        conn.execute("UPDATE cars SET status = 'available' WHERE id = ?", (r['car_id'],))

    conn.execute('DELETE FROM reservations WHERE user_id = ?', (user_id,))
    conn.execute('DELETE FROM users WHERE id = ?', (user_id,))
    conn.commit()
    conn.close()

    flash('Konto użytkownika oraz jego rezerwacje zostały usunięte.', 'info')
    return redirect(url_for('dashboard'))

if __name__ == '__main__':
    app.run(debug=True)