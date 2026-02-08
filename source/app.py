#!/usr/bin/env python3
"""
A lightweight web application for managing project finances within a freelancing team.

The application is built using Python's standard library only – it runs a small
HTTP server via the `http.server` module and stores persistent data in an
SQLite3 database.  It's designed to help small groups track project incomes,
expenses, distribution of earnings (fixed and percentage based), debts between
participants and the settlement of those debts.  Each project operates in a
single currency (for example USD or ARS) and participants are free to join or
leave projects at any time.  Payments may optionally be invoiced by a
monotributista; in that case the application calculates the proportional tax
cost and registers it as a project expense.

The core logic of the app closely follows the description provided by the
requesting user: payments are distributed according to a strict priority
ordering (expenses first, then fixed amounts/absolute percentages, and
finally variable percentages).  Debts are created per payment and may be
settled fully or partially at any time.  A global summary page aggregates
balances for each participant across all projects and currencies.

To run the application:

    $ python3 app.py

By default it binds to http://127.0.0.1:8000.  You can then navigate to that
address with a browser and interact with the UI to create participants,
projects, expenses, payments and debt settlements.
"""

import webbrowser
import http.server
from pysqlcipher3 import dbapi2 as sqlite3
import urllib.parse
import urllib.request
import html
import json
import sys
import datetime
import os
import smtplib
import subprocess
import threading
import time
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Any, Dict, List, Tuple, Optional

from dotenv import load_dotenv
load_dotenv()

# Database file path.  The database will be created automatically on first
# run.  If you wish to reset the database simply delete this file.

# OLD LINE -> WORKS FINE IF DOING python app.py FROM THE SCRIPT'S DIRECTORY
#DB_PATH = os.path.join(os.path.dirname(__file__), 'data.db')

def get_application_path():
    """Returns the base path for the application, whether running as a script or a frozen exe."""
    if getattr(sys, 'frozen', False):
        # If the application is run as a bundle/executable
        return os.path.dirname(sys.executable)
    else:
        # If the application is run as a normal .py script
        return os.path.dirname(__file__)

application_path = get_application_path()
DB_PATH = os.path.join(application_path, 'data.db')


def _git_relpath(path: str) -> str:
    """Return a POSIX-style path relative to the git repo root."""
    return os.path.relpath(path, application_path).replace('\\', '/')

# Contraseñas
AUTH_PASSWORD = os.environ.get("APP_AUTH_PASSWORD")
GUEST_PASSWORD = os.environ.get("APP_GUEST_PASSWORD")

# Configuración de email
EMAIL_SENDER = "toximedia.shared@gmail.com"
# IMPORTANTE: Reemplaza esta contraseña con tu "Contraseña de aplicación" de Gmail
# Para generarla: Google Account → Seguridad → Verificación en 2 pasos → Contraseñas de aplicaciones
EMAIL_PASSWORD = os.environ.get("EMAIL_APP_PASSWORD")
EMAIL_ENABLED = EMAIL_PASSWORD is not None

def parse_cookies(header: Optional[str]) -> Dict[str, str]:
    if not header:
        return {}
    cookies = {}
    for part in header.split(';'):
        if '=' in part:
            k, v = part.strip().split('=', 1)
            cookies[k] = v
    return cookies


def send_debt_settlement_email(from_participant: Dict[str, Any], to_participant: Dict[str, Any], 
                                amount: float, currency: str, project_name: str) -> Tuple[bool, str]:
    """
    Envía emails a ambos participantes notificando el saldo de una deuda.
    Retorna (éxito, mensaje_error).
    """
    if not EMAIL_ENABLED:
        return (False, "Email no configurado")
    
    from_email = from_participant.get('email')
    to_email = to_participant.get('email')
    
    # Si ninguno tiene email, no hay nada que hacer
    if not from_email and not to_email:
        return (True, "")  # No es error, simplemente no hay destinatarios
    
    try:
        # Conectar al servidor SMTP de Gmail
        server = smtplib.SMTP('smtp.gmail.com', 587)
        server.starttls()
        server.login(EMAIL_SENDER, EMAIL_PASSWORD)
        
        success_count = 0
        
        # Email al que pagó (from_participant)
        if from_email:
            msg = MIMEMultipart('alternative')
            msg['Subject'] = f'✓ Pago registrado - {project_name}'
            msg['From'] = EMAIL_SENDER
            msg['To'] = from_email
            
            # Obtener alias si existe
            to_alias = to_participant.get('alias')
            alias_text = f" (alias: {to_alias})" if to_alias else ""
            
            body = f"""Hola {from_participant['name']},

Se ha registrado exitosamente un pago que realizaste:

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
PROYECTO: {project_name}
MONTO: {amount:,.2f} {currency}
A: {to_participant['name']}{alias_text}
FECHA: {datetime.date.today().strftime('%d/%m/%Y')}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Este email es una confirmación automática generada por TOXI Finanzas.
Puedes consultar el estado de tus proyectos en cualquier momento ingresando a la aplicación.

Saludos,
El equipo de TOXI Finanzas
"""
            msg.attach(MIMEText(body, 'plain'))
            server.send_message(msg)
            success_count += 1
        
        # Email al que recibió (to_participant)
        if to_email:
            msg = MIMEMultipart('alternative')
            msg['Subject'] = f'💰 Pago recibido - {project_name}'
            msg['From'] = EMAIL_SENDER
            msg['To'] = to_email
            
            body = f"""Hola {to_participant['name']},

¡Buenas noticias! Se ha registrado un pago que recibiste:

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
PROYECTO: {project_name}
MONTO: {amount:,.2f} {currency}
DE: {from_participant['name']}
FECHA: {datetime.date.today().strftime('%d/%m/%Y')}
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Este email es una confirmación automática generada por TOXI Finanzas.
Puedes consultar el estado de tus proyectos en cualquier momento ingresando a la aplicación.

Saludos,
El equipo de TOXI Finanzas
"""
            msg.attach(MIMEText(body, 'plain'))
            server.send_message(msg)
            success_count += 1
        
        server.quit()
        return (True, f"{success_count} email(s) enviado(s)")
        
    except Exception as e:
        return (False, f"Error al enviar email: {str(e)}")


def run_git_sync(commit_message: str) -> Tuple[bool, str]:
    """Sincroniza exclusivamente el archivo data.db con el repositorio remoto."""
    repo_path = application_path
    db_rel = _git_relpath(DB_PATH)
    try:
        status_proc = subprocess.run(
            ["git", "status", "--porcelain", "--", db_rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False
        )
        if status_proc.returncode != 0:
            message = status_proc.stderr.strip() or status_proc.stdout.strip()
            return False, message or "No se pudo consultar el estado de data.db."

        if not status_proc.stdout.strip():
            return True, "No hay cambios en data.db para sincronizar."

        add_proc = subprocess.run(
            ["git", "add", db_rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False
        )
        if add_proc.returncode != 0:
            message = add_proc.stderr.strip() or add_proc.stdout.strip()
            return False, message or "Error al preparar data.db para el commit."

        commit_proc = subprocess.run(
            ["git", "commit", "-m", commit_message, "--", db_rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False
        )

        details: List[str] = []
        if commit_proc.returncode != 0:
            combined = (commit_proc.stdout or "") + (commit_proc.stderr or "")
            if "nothing to commit" in combined.lower():
                details.append("No había cambios para commitear.")
            else:
                message = commit_proc.stderr.strip() or commit_proc.stdout.strip()
                return False, message or "Error al ejecutar 'git commit'."
        else:
            details.append(commit_proc.stdout.strip())

        push_proc = subprocess.run(
            ["git", "push"],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False
        )
        if push_proc.returncode != 0:
            message = push_proc.stderr.strip() or push_proc.stdout.strip()
            return False, message or "Error al ejecutar 'git push'."

        if push_proc.stdout:
            details.append(push_proc.stdout.strip())

        info = "\n".join([line for line in details if line])
        return True, info or "Sin salida de git."
    except Exception as exc:
        return False, str(exc)


def git_has_pending_changes() -> Tuple[Optional[bool], Optional[str]]:
    """Indica si data.db tiene cambios sin sincronizar."""
    try:
        db_rel = _git_relpath(DB_PATH)
        proc = subprocess.run(
            ["git", "status", "--porcelain", "--", db_rel],
            cwd=application_path,
            capture_output=True,
            text=True,
            check=False
        )
        if proc.returncode != 0:
            message = proc.stderr.strip() or proc.stdout.strip()
            return None, message or "No se pudo obtener el estado de data.db."
        output = proc.stdout.strip()
        return bool(output), None
    except Exception as exc:
        return None, str(exc)


def restore_database_from_git() -> Tuple[bool, str]:
    """Restaura data.db al estado del repositorio descartando cambios locales."""
    repo_path = application_path
    db_rel = _git_relpath(DB_PATH)
    try:
        ls_proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", db_rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False
        )
        if ls_proc.returncode != 0:
            message = ls_proc.stderr.strip() or ls_proc.stdout.strip()
            return False, message or "data.db no está versionado en el repositorio."

        checkout_proc = subprocess.run(
            ["git", "checkout", "--", db_rel],
            cwd=repo_path,
            capture_output=True,
            text=True,
            check=False
        )
        if checkout_proc.returncode != 0:
            message = checkout_proc.stderr.strip() or checkout_proc.stdout.strip()
            return False, message or "No se pudo restaurar data.db desde git."

        return True, "data.db fue restaurado al estado del repositorio."
    except Exception as exc:
        return False, str(exc)

def dict_factory(cursor: sqlite3.Cursor, row: Tuple[Any, ...]) -> Dict[str, Any]:
    """Utility to convert query results into dictionaries."""
    return {col[0]: row[idx] for idx, col in enumerate(cursor.description)}


def init_db() -> None:
    """Initialise the SQLite database with all required tables + lightweight migrations."""
    conn = sqlite3.connect(DB_PATH)
    with conn:
        # *** NUEVA LÍNEA: Proporcionar la clave para descifrar/cifrar la BD ***
        conn.execute(f"PRAGMA key = '{AUTH_PASSWORD}'")

        # Create tables
        sql_script = """
        CREATE TABLE IF NOT EXISTS participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE
        );

        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            total_amount REAL NOT NULL,
            currency TEXT NOT NULL,
            is_open INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS project_participants (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            participant_id INTEGER NOT NULL,
            fixed_type TEXT NOT NULL DEFAULT 'none',
            fixed_value REAL NOT NULL DEFAULT 0.0,
            variable_type TEXT NOT NULL DEFAULT 'none',
            variable_value REAL NOT NULL DEFAULT 0.0,
            allocated_fixed REAL NOT NULL DEFAULT 0.0,
            allocated_variable REAL NOT NULL DEFAULT 0.0,
            removed INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (project_id) REFERENCES projects(id),
            FOREIGN KEY (participant_id) REFERENCES participants(id)
        );

        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            participant_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            description TEXT,
            date TEXT NOT NULL,
            allocated_amount REAL NOT NULL DEFAULT 0.0,
            FOREIGN KEY (project_id) REFERENCES projects(id),
            FOREIGN KEY (participant_id) REFERENCES participants(id)
        );

        -- NOTA: payment_id puede ser NULL (para deudas 'personal')
        CREATE TABLE IF NOT EXISTS debts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id INTEGER NOT NULL,
            payment_id INTEGER,
            from_participant_id INTEGER NOT NULL,
            to_participant_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            type TEXT NOT NULL,
            settled_amount REAL NOT NULL DEFAULT 0.0,
            expense_id INTEGER,
            FOREIGN KEY (project_id) REFERENCES projects(id),
            FOREIGN KEY (payment_id) REFERENCES payments(id),
            FOREIGN KEY (from_participant_id) REFERENCES participants(id),
            FOREIGN KEY (to_participant_id) REFERENCES participants(id)
        );

        CREATE TABLE IF NOT EXISTS debt_settlements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            debt_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            date TEXT NOT NULL,
            FOREIGN KEY (debt_id) REFERENCES debts(id)
        );
        """
        conn.executescript(sql_script)

        # Campos extra en participants
        for col, ctype in [
            ('email', 'TEXT'),
            ('dni', 'TEXT'),
            ('cuil', 'TEXT'),
            ('phone', 'TEXT'),
            ('alias', 'TEXT')
        ]:
            try:
                conn.execute(f"ALTER TABLE participants ADD COLUMN {col} {ctype}")
            except sqlite3.OperationalError:
                pass
        for col in [
            ('monotributo_annual_cost', 'REAL NOT NULL DEFAULT 0.0'),
            ('monotributo_annual_income_limit', 'REAL NOT NULL DEFAULT 0.0'),
        ]:
            try:
                conn.execute(f"ALTER TABLE participants ADD COLUMN {col[0]} {col[1]}")
            except sqlite3.OperationalError:
                pass

        # Asegurar columnas "nuevas" en project_participants (compat)
        for col, ctype in [
            ('fixed_type', "TEXT NOT NULL DEFAULT 'none'"),
            ('fixed_value', 'REAL NOT NULL DEFAULT 0.0'),
            ('variable_type', "TEXT NOT NULL DEFAULT 'none'"),
            ('variable_value', 'REAL NOT NULL DEFAULT 0.0'),
        ]:
            try:
                conn.execute(f"ALTER TABLE project_participants ADD COLUMN {col} {ctype}")
            except sqlite3.OperationalError:
                pass
        for col, ctype in [
            ('compensation_type', "TEXT NOT NULL DEFAULT 'none'"),
            ('value', 'REAL NOT NULL DEFAULT 0.0'),
        ]:
            try:
                conn.execute(f"ALTER TABLE project_participants ADD COLUMN {col} {ctype}")
            except sqlite3.OperationalError:
                pass

        # Estado del proyecto
        try:
            conn.execute("ALTER TABLE projects ADD COLUMN status TEXT NOT NULL DEFAULT 'open_collecting'")
        except sqlite3.OperationalError:
            pass

        # Grupos
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE
                )
            """)
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE projects ADD COLUMN group_id INTEGER")
        except sqlite3.OperationalError:
            pass

        # Campo expense_id en debts
        try:
            conn.execute("ALTER TABLE debts ADD COLUMN expense_id INTEGER")
        except sqlite3.OperationalError:
            pass

        # Tabla de recursos del proyecto
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS project_resources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_id INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    link_text TEXT NOT NULL,
                    FOREIGN KEY (project_id) REFERENCES projects(id)
                )
            """)
        except sqlite3.OperationalError:
            pass

        # --- MIGRACIÓN: permitir payment_id NULL en debts (si aún tiene NOT NULL) ---
        try:
            row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='debts'").fetchone()
            sql_def = row[0] if row else ""
            if "payment_id INTEGER NOT NULL" in sql_def:
                conn.executescript("""
                    PRAGMA foreign_keys=off;
                    CREATE TABLE debts_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        project_id INTEGER NOT NULL,
                        payment_id INTEGER,
                        from_participant_id INTEGER NOT NULL,
                        to_participant_id INTEGER NOT NULL,
                        amount REAL NOT NULL,
                        type TEXT NOT NULL,
                        settled_amount REAL NOT NULL DEFAULT 0.0,
                        expense_id INTEGER,
                        FOREIGN KEY (project_id) REFERENCES projects(id),
                        FOREIGN KEY (payment_id) REFERENCES payments(id),
                        FOREIGN KEY (from_participant_id) REFERENCES participants(id),
                        FOREIGN KEY (to_participant_id) REFERENCES participants(id)
                    );
                    INSERT INTO debts_new (id, project_id, payment_id, from_participant_id, to_participant_id, amount, type, settled_amount, expense_id)
                    SELECT id, project_id, payment_id, from_participant_id, to_participant_id, amount, type, settled_amount, expense_id
                    FROM debts;
                    DROP TABLE debts;
                    ALTER TABLE debts_new RENAME TO debts;
                    PRAGMA foreign_keys=on;
                """)
        except Exception:
            pass


        # Normalizar nulls legacy
        try:
            conn.execute("UPDATE project_participants SET compensation_type = 'none' WHERE compensation_type IS NULL")
            conn.execute("UPDATE project_participants SET value = 0.0 WHERE value IS NULL")
        except Exception:
            pass
    conn.close()


def get_db_connection() -> sqlite3.Connection:
    """Return a connection to the SQLite database using a row factory."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute(f"PRAGMA key = '{AUTH_PASSWORD}'")
    conn.row_factory = dict_factory
    return conn


def parse_post_body(body: str) -> Dict[str, Any]:
    """Parse an application/x-www-form-urlencoded body into a dictionary."""
    result: Dict[str, Any] = {}
    pairs = urllib.parse.parse_qs(body, keep_blank_values=True)
    for k, v in pairs.items():
        # Flatten single values
        if len(v) == 1:
            result[k] = v[0]
        else:
            result[k] = v
    return result


def format_currency(amount: float, currency: str) -> str:
    """
    Muestra miles con coma y:
    - sin decimales si |monto| >= 5
    - con 2 decimales si |monto| < 5
    """
    abs_amt = abs(amount)
    if abs_amt < 5 and abs_amt > 0:
        num = f"{amount:,.1f}"   # ej: 4.50 -> "4.50", 0 -> "0.00"
    else:
        num = f"{amount:,.0f}"   # ej: 125133.00 -> "125,133"
    if currency:
        return f"{num}\u00A0{html.escape(currency)}"
    else:
        return num


def fetch_usd_ars_official_rate(timeout: float = 5.0) -> Optional[float]:
    """
    Intenta obtener el tipo de cambio oficial USD/ARS (ARS por 1 USD).
    Devuelve None si no es posible.
    Fuentes (sin API key), en orden:
      1) dolarapi.com (oficial)
      2) bluelytics (oficial)
      3) dolarsi (Oficial)
    """
    def _get(url):
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.read()

    # 1) dolarapi.com
    try:
        data = json.loads(_get("https://dolarapi.com/v1/dolares/oficial").decode("utf-8"))
        # Usamos 'venta' para unificar criterio
        v = float(data.get("venta"))  # ARS por USD
        if v > 0:
            return v
    except Exception:
        pass

    # 2) bluelytics
    try:
        data = json.loads(_get("https://api.bluelytics.com.ar/v2/latest").decode("utf-8"))
        oficial = data.get("oficial") or {}
        # value_avg o value_sell están en ARS por USD
        for k in ("value_avg", "value_sell", "value_buy"):
            v = oficial.get(k)
            if isinstance(v, (int, float)) and v > 0:
                return float(v)
    except Exception:
        pass

    # 3) dolarsi
    try:
        data = json.loads(_get("https://www.dolarsi.com/api/api.php?type=valoresprincipales").decode("utf-8"))
        for item in data:
            casa = item.get("casa") or {}
            if (casa.get("nombre") or casa.get("Nombre") or "").lower().startswith("oficial"):
                venta = (casa.get("venta") or casa.get("venta").replace(",", ".")) if casa.get("venta") else None
                if venta:
                    v = float(str(venta).replace(",", "."))
                    if v > 0:
                        return v
    except Exception:
        pass

    return None



class FinanceHandler(http.server.BaseHTTPRequestHandler):
    """
    HTTP request handler for the finance web application.

    The handler processes both GET and POST requests, dispatching based on the
    URL path.  Dynamic pages are rendered by constructing HTML within Python.
    """

    READONLY_BLOCKED_GET_PATHS = {
        '/projects/new',
        '/project/add_participant',
        '/project/remove_participant',
        '/project/edit_participant',
        '/project/close',
        '/project/open',
        '/project/delete',
        '/project/add_expense',
        '/project/add_payment',
        '/project/edit',
        '/project/add_resource',
        '/project/delete_resource',
        '/expense/edit',
        '/expense/restructure',
        '/expense/delete',
        '/payment/edit',
        '/payment/delete',
        '/settlement/delete',
        '/participants/new',
        '/participant/edit',
        '/participant/delete',
        '/group/edit',
        '/group/delete',
        '/debt/delete',
        '/database/restore',
    }

    READONLY_ALLOWED_POST_PATHS = {'/logout'}
    def is_authenticated(self) -> bool:
        """Autenticado si hay cookie de sesión o 'recordarme' persistente."""
        cookies = parse_cookies(self.headers.get('Cookie'))
        auth_cookie = cookies.get('auth')
        remember_cookie = cookies.get('remember_me')
        # Compatibilidad con versiones previas donde el valor era 'yes'
        valid_values = {'admin', 'guest', 'yes'}
        return (auth_cookie in valid_values) or (remember_cookie in valid_values)

    def user_role(self) -> str:
        """Devuelve el rol del usuario actual: 'admin', 'guest' o ''."""
        cookies = parse_cookies(self.headers.get('Cookie'))
        role = cookies.get('auth') or cookies.get('remember_me') or ''
        if role == 'yes':  # compatibilidad
            return 'admin'
        if role in ('admin', 'guest'):
            return role
        return ''

    def has_write_access(self) -> bool:
        """Indica si el usuario autenticado puede modificar datos."""
        return self.user_role() == 'admin'

    def redirect_readonly(self) -> None:
        """Redirige al usuario en modo solo lectura sin mostrar un error."""
        target = self.headers.get('Referer') or '/'
        self.redirect(target)

    def handle_login_form(self, error_message: Optional[str] = None) -> None:
        """Renderiza el formulario de login."""
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ''
        body = f"""
        <h1>Ingreso a TOXI Finanzas</h1>
        {error_html}
        <form method="post" action="/login">
            <label for="password">Contraseña:</label><br>
            <input type="password" id="password" name="password" required><br>
            <label><input type="checkbox" name="remember_me" value="yes"> Recordarme</label><br><br>
            <input type="submit" value="Entrar">
        </form>
        """
        self.respond('Login', body)

    def handle_login_post(self, data: Dict[str, Any]) -> None:
        password = data.get('password', '')
        remember = data.get('remember_me') == 'yes'

        role: Optional[str]
        if password == AUTH_PASSWORD:
            role = 'admin'
        elif GUEST_PASSWORD and password == GUEST_PASSWORD:
            role = 'guest'
        else:
            self.handle_login_form('Contraseña incorrecta.')
            return

        # OK: crear sesión SIEMPRE y opcionalmente el 'recordarme'
        self.send_response(303)
        self.send_header('Location', '/')
        # Sesión (se borra al cerrar el navegador)
        self.send_header('Set-Cookie', f'auth={role}; Path=/')
        if remember:
            # Persistente 7 días
            self.send_header('Set-Cookie', f'remember_me={role}; Path=/; Max-Age=604800')
        self.end_headers()

    
    def handle_logout(
        self,
        error_message: Optional[str] = None,
        status_message: Optional[str] = None,
        message_prefill: str = "",
        shutdown_prefill: Optional[bool] = None,
    ) -> None:
        """Mostrar formulario de cierre de sesión con opción de sincronizar con Git y cerrar la app."""
        git_dirty, git_error = git_has_pending_changes()

        if git_error:
            warning = f"No se pudo verificar el estado de git: {git_error}"
            error_message = (f"{error_message}\n{warning}" if error_message else warning)

        if git_dirty is False:
            status_message = status_message or 'No se detectaron cambios pendientes en el repositorio.'

        error_html = f"<p class='error'>⚠ {html.escape(error_message)}</p>" if error_message else ''
        status_html = f"<p class='success'>✓ {html.escape(status_message)}</p>" if status_message else ''
        message_value = html.escape(message_prefill, quote=True)
        shutdown_checked = bool(shutdown_prefill)
        shutdown_attr = "checked" if shutdown_checked else ""

        if self.has_write_access():
            guest_notice = ''
            save_button_html = (
                "<button type=\"submit\" name=\"action\" value=\"save\" "
                "style=\"flex:1;padding:10px;background:#007bff;color:white;border:none;border-radius:4px;cursor:pointer;\">"
                "Guardar en la nube y cerrar sesión</button>"
            )
            shutdown_control = (
                "<label style=\"display:flex;align-items:center;gap:6px;margin-top:8px;\">"
                f"<input type=\"checkbox\" name=\"shutdown_app\" value=\"yes\" {shutdown_attr}> "
                "Cerrar la aplicación al salir (solo afecta esta sesión)</label>"
            )
        else:
            guest_notice = (
                "<p class='status-yellow' style='padding:8px;border-radius:4px;'>"
                "Estás navegando en modo invitado: podés ver la información pero no sincronizar cambios con la nube." 
                "</p>"
            )
            save_button_html = (
                "<button type=\"button\" style=\"flex:1;padding:10px;background:#d6d8db;color:#6c757d;border:none;border-radius:4px;cursor:not-allowed;\" "
                "title=\"Disponible solo para accesos con contraseña completa\">Guardar en la nube y cerrar sesión</button>"
            )
            shutdown_control = (
                "<label style=\"display:flex;align-items:center;gap:6px;margin-top:8px;color:#6c757d;\">"
                "<input type=\"checkbox\" disabled> Cerrar la aplicación al salir (disponible solo para accesos con contraseña completa)</label>"
            )
        body = f"""
        <h1>Cerrar sesión</h1>
        <p>Antes de salir, podés sincronizar tus cambios con la nube (GitHub). Si elegís no sincronizar, los cambios locales —incluida la base de datos— permanecerán guardados solo en esta computadora.</p>
        {status_html}
        {error_html}
        {guest_notice}
        <form method="post" action="/logout" style="max-width:520px;">
            <label for="commit_message">Describe los cambios (opcional):</label><br>
            <textarea id="commit_message" name="message" rows="4" style="width:100%;margin:6px 0 16px 0;resize:vertical;">{message_value}</textarea>
            <div style="margin-bottom:12px;">{shutdown_control}</div>
            <div style="display:flex;flex-wrap:wrap;gap:12px;">
                {save_button_html}
                <button type="submit" name="action" value="quit" style="flex:1;padding:10px;background:#6c757d;color:white;border:none;border-radius:4px;cursor:pointer;">Cerrar sin guardar</button>
            </div>
        </form>
        <p style="font-size:13px;color:#555;">Sugerencia: deja el campo en blanco para usar un mensaje automático.</p>
        <p><a class="button" href="/">Volver al inicio</a></p>
        """
        self.respond('Cerrar sesión', body)

    def handle_logout_post(self, data: Dict[str, Any]) -> None:
        """Procesar la elección del usuario al cerrar sesión."""
        action = (data.get('action') or '').strip().lower()
        message_prefill = (data.get('message') or '').strip()
        shutdown_requested = False
        if self.has_write_access():
            shutdown_requested = data.get('shutdown_app') == 'yes'

        if not action:
            self.handle_logout(
                error_message='Selecciona una de las opciones para continuar.',
                message_prefill=message_prefill,
                shutdown_prefill=shutdown_requested,
            )
            return

        if action == 'save':
            if not self.has_write_access():
                self.handle_logout(
                    error_message='No tienes permisos para sincronizar cambios en modo invitado.',
                    message_prefill=message_prefill,
                    shutdown_prefill=shutdown_requested,
                )
                return
            commit_message = message_prefill or f"Auto-sync desde TOXI Finanzas ({datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')})"
            success, details = run_git_sync(commit_message)
            if not success:
                self.handle_logout(
                    error_message=f"No se pudo guardar en la nube: {details}",
                    message_prefill=message_prefill,
                    shutdown_prefill=shutdown_requested,
                )
                return

            info_parts = [
                "<p class='success'>✓ Cambios sincronizados correctamente con la nube.</p>",
            ]
            if details:
                info_parts.append(
                    "<pre style='white-space:pre-wrap;background:#f8f9fa;padding:10px;border-radius:4px;border:1px solid #ddd;max-height:240px;overflow:auto;'>"
                    f"{html.escape(details)}"
                    "</pre>"
                )
            if shutdown_requested:
                info_parts.append("<p>La aplicación se cerrará en breve.</p>")
            else:
                info_parts.append("<p>La sesión se cerró y la aplicación continuará en ejecución.</p>")
            self.render_logout_completion('Sesión cerrada', '\n'.join(info_parts), shutdown_app=shutdown_requested)
            return

        if action == 'quit':
            info_lines = [
                "<p>La sesión se cerrará sin sincronizar cambios con la nube.</p>",
                "<p class='status-yellow' style='padding:8px;border-radius:4px;'>Los cambios locales (incluida la base de datos) permanecen guardados solo en este equipo.</p>",
            ]
            if shutdown_requested:
                info_lines.append("<p>La aplicación se cerrará en breve.</p>")
            else:
                info_lines.append("<p>La aplicación continuará en ejecución tras cerrar la sesión.</p>")
            info = ''.join(info_lines)
            self.render_logout_completion('Sesión cerrada', info, shutdown_app=shutdown_requested)
            return

        self.handle_logout(
            error_message='Acción desconocida. Intenta nuevamente.',
            message_prefill=message_prefill,
            shutdown_prefill=shutdown_requested,
        )

    def handle_database_restore_confirm(self) -> None:
        """Mostrar confirmación antes de restaurar data.db desde git."""
        if not self.has_write_access():
            self.redirect_readonly()
            return

        git_dirty, git_error = git_has_pending_changes()
        status_html: str
        if git_error:
            status_html = (
                f"<p class='error'>No se pudo verificar el estado de git: {html.escape(git_error)}</p>"
            )
        elif git_dirty:
            status_html = (
                "<p class='status-yellow' style='padding:8px;border-radius:4px;'>"
                "Hay cambios locales en data.db. Restaurarlo descartará esos cambios."
                "</p>"
            )
        else:
            status_html = (
                "<p class='success'>No se detectaron cambios locales en data.db.</p>"
            )

        body = f"""
        <h1>Deshacer cambios de data.db</h1>
        <p>Esta acción reemplaza el archivo <code>data.db</code> con la versión actualmente guardada en el repositorio.</p>
        <p><strong>Atención:</strong> los datos no sincronizados se perderán y no se pueden recuperar desde la aplicación.</p>
        {status_html}
        <form method="post" action="/database/restore" style="margin-top:18px;display:flex;flex-wrap:wrap;gap:12px;">
            <button type="submit" name="action" value="restore" class="button" style="flex:0 0 auto;background:#dc3545;">Sí, restaurar data.db</button>
            <a class="button" href="/">Cancelar</a>
        </form>
        """
        self.respond('Deshacer cambios', body)

    def handle_database_restore_post(self, data: Dict[str, Any]) -> None:
        """Ejecuta la restauración de data.db desde git."""
        if not self.has_write_access():
            self.redirect_readonly()
            return

        action = (data.get('action') or '').strip().lower()
        if action != 'restore':
            self.redirect('/database/restore')
            return

        success, message = restore_database_from_git()
        if success:
            try:
                init_db()
            except Exception as exc:
                success = False
                message = f"Se restauró data.db, pero al reabrir la base surgió un error: {exc}"

        if success:
            status_html = f"<p class='success'>✓ {html.escape(message)}</p>"
            body = (
                "<h1>Restauración completada</h1>"
                f"{status_html}"
                "<p>La base de datos se reinicializó con el contenido del repositorio.</p>"
                "<p><a class='button' href='/'>Volver al inicio</a></p>"
            )
        else:
            status_html = f"<p class='error'>⚠ {html.escape(message)}</p>"
            body = (
                "<h1>Error al restaurar</h1>"
                f"{status_html}"
                "<p>Los datos locales no se modificaron. Podés intentar nuevamente o cancelar.</p>"
                "<p><a class='button' href='/'>Volver al inicio</a> "
                "<a class='button' href='/database/restore'>Volver a intentar</a></p>"
            )

        self.respond('Deshacer cambios', body)

    def render_logout_completion(self, title: str, message_html: str, shutdown_app: bool = True) -> None:
        """Enviar la respuesta final de logout, limpiar cookies y, opcionalmente, apagar el servidor."""
        if shutdown_app:
            body = f"""
            <h1>{html.escape(title)}</h1>
            {message_html}
            <p>Si la ventana no se cierra automáticamente, podés cerrarla manualmente.</p>
            <script>
            window.close();
            setTimeout(function() {{
                document.body.innerHTML = '<h1>{html.escape(title)}</h1><p>Puedes cerrar esta pestaña manualmente.</p>';
            }}, 2000);
            </script>
            """
        else:
            body = f"""
            <h1>{html.escape(title)}</h1>
            {message_html}
            <p>La sesión se cerró, pero la aplicación continúa ejecutándose.</p>
            <p><a class="button" href="/login">Volver a iniciar sesión</a></p>
            <script>
            setTimeout(function() {{ window.location.href = '/login'; }}, 2500);
            </script>
            """
        page = self.render_template(title, body)
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(page)))
        self.send_header('Set-Cookie', 'auth=; Path=/; Max-Age=0')
        self.send_header('Set-Cookie', 'remember_me=; Path=/; Max-Age=0')
        self.end_headers()
        self.wfile.write(page)

        if shutdown_app:
            def shutdown_server():
                time.sleep(1)
                print('\nCerrando servidor por logout...')
                os._exit(0)

            threading.Thread(target=shutdown_server, daemon=True).start()


    def render_template(self, title: str, body: str) -> bytes:
        """Wrap provided HTML body with a basic HTML template."""
        # Use format() instead of f-string to avoid issues with braces in CSS
        # Define a light, modern style for the entire app.  Tables are bordered and striped,
        # buttons are colored consistently and forms are laid out clearly.  We avoid using
        # f-strings here to prevent accidental interpolation of braces from the CSS.
        style = """
        body {
            font-family: Arial, Helvetica, sans-serif;
            margin: 0;
            padding: 20px;
            background-color: #f5f5f5;
        }
        h1, h2, h3 {
            color: #333;
            margin-top: 0;
        }
        table {
            border-collapse: collapse;
            width: 100%;
            margin-bottom: 20px;
            background-color: white;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        }
        th, td {
            border: 1px solid #ddd;
            padding: 8px;
        }
        th {
            background-color: #f0f0f0;
            font-weight: bold;
        }
        tr:nth-child(even) {
            background-color: #fafafa;
        }
        .error {
            color: #d9534f;
            font-weight: bold;
        }
        .success {
            color: #28a745;
            font-weight: bold;
        }
        .button {
            display: inline-block;
            padding: 6px 12px;
            margin: 4px 0;
            background: #007bff;
            color: #fff;
            text-decoration: none;
            border-radius: 4px;
            font-size: 14px;
        }
        .button:hover {
            background: #0056b3;
        }
        .button.disabled,
        .button.disabled:hover {
            background: #adb5bd;
            color: #f8f9fa;
            cursor: not-allowed;
            pointer-events: none;
        }
        form {
            margin-bottom: 20px;
            background-color: white;
            padding: 15px;
            border: 1px solid #ddd;
            border-radius: 4px;
            box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        }
        label {
            font-weight: bold;
        }
        input[type=text], input[type=number], select, input[type=date], input[type=email] {
            padding: 6px;
            margin: 4px 0 10px 0;
            width: 100%;
            box-sizing: border-box;
            border: 1px solid #ccc;
            border-radius: 4px;
        }
        input[type=submit] {
            padding: 8px 16px;
            background: #28a745;
            color: white;
            border: none;
            border-radius: 4px;
            cursor: pointer;
            font-size: 14px;
        }
        input[type=submit]:hover {
            background: #1e7e34;
        }
        fieldset {
            border: 1px solid #ccc;
            padding: 10px;
            margin-top: 10px;
            border-radius: 4px;
        }
        legend {
            font-weight: bold;
        }
        /* Status colour coding (for table rows) */
        tr.status-red, tr.status-red td {
            background-color: #f8d7da !important;
        }
        tr.status-yellow, tr.status-yellow td {
            background-color: #fff3cd !important;
        }
        tr.status-green, tr.status-green td {
            background-color: #d4edda !important;
        }
        tr.status-blue, tr.status-blue td {
            background-color: #d1ecf1 !important;
        }
        """
        template = """
        <!doctype html>
        <html lang="es">
        <head>
            <meta charset="utf-8">
            <title>{title}</title>
            <style>
            {style}
            </style>
        </head>
        <body>
        {body}
        </body>
        </html>
        """
        html_content = template.format(title=html.escape(title), style=style, body=body)
        return html_content.encode('utf-8')

    def redirect(self, location: str) -> None:
        """Send an HTTP redirect response to the client."""
        self.send_response(303)
        self.send_header('Location', location)
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        params = urllib.parse.parse_qs(parsed.query)

        # Login y logout no requieren sesión previa
        if path == '/login':
            # Si ya hay sesión o recordarme, mandá directo al índice
            if self.is_authenticated():
                self.redirect('/')
            else:
                self.handle_login_form()
            return

        if path == '/logout':
            self.handle_logout()
            return

        # Todo lo demás requiere estar autenticado
        if not self.is_authenticated():
            self.redirect('/login')
            return

        if path in self.READONLY_BLOCKED_GET_PATHS and not self.has_write_access():
            self.redirect_readonly()
            return

        try:
            if path == '/' or path == '/index.html':
                self.handle_index()
            elif path == '/projects/new':
                self.handle_project_new(params)
            elif path == '/project':
                # Expect project id in query
                if 'id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_project_view(int(params['id'][0]))
            elif path == '/project/add_participant':
                # GET form to add participant
                if 'project_id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_add_participant_form(int(params['project_id'][0]))
            elif path == '/project/remove_participant':
                # Remove a participant from project
                if 'pp_id' not in params or 'project_id' not in params:
                    self.send_error(400, 'Missing parameters')
                    return
                self.handle_remove_project_participant(int(params['project_id'][0]), int(params['pp_id'][0]))
            elif path == '/project/edit_participant':
                if 'pp_id' not in params:
                    self.send_error(400, 'Missing project participant id')
                    return
                self.handle_edit_project_participant_form(int(params['pp_id'][0]))
            elif path == '/project/close':
                # Close a project
                if 'id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_project_close(int(params['id'][0]))
            elif path == '/project/open':
                # Reopen a project
                if 'id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_project_open(int(params['id'][0]))
            elif path == '/project/delete':
                # Delete a project entirely
                if 'id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_project_delete(int(params['id'][0]))
            elif path == '/project/add_expense':
                if 'project_id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_add_expense_form(int(params['project_id'][0]))
            elif path == '/project/add_payment':
                if 'project_id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_add_payment_form(int(params['project_id'][0]))
            elif path == '/payment/debts':
                if 'payment_id' not in params:
                    self.send_error(400, 'Missing payment id')
                    return
                self.handle_payment_debts(int(params['payment_id'][0]))
            elif path == '/project/simplified':
                if 'id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_simplified_debts(int(params['id'][0]))
            elif path == '/expense/edit':
                if 'id' not in params:
                    self.send_error(400, 'Missing expense id')
                    return
                self.handle_edit_expense_form(int(params['id'][0]))
            elif path == '/expense/restructure':
                if 'id' not in params:
                    self.send_error(400, 'Missing expense id')
                    return
                self.handle_restructure_expense_form(int(params['id'][0]))
            elif path == '/expense/delete':
                if 'id' not in params:
                    self.send_error(400, 'Missing expense id')
                    return
                self.handle_delete_expense(int(params['id'][0]))
            elif path == '/payment/edit':
                if 'id' not in params:
                    self.send_error(400, 'Missing payment id')
                    return
                self.handle_edit_payment_form(int(params['id'][0]))
            elif path == '/payment/delete':
                if 'id' not in params:
                    self.send_error(400, 'Missing payment id')
                    return
                self.handle_delete_payment(int(params['id'][0]))
            elif path == '/settlement/delete':
                if 'id' not in params:
                    self.send_error(400, 'Missing settlement id')
                    return
                self.handle_delete_settlement(int(params['id'][0]))
            elif path == '/participants':
                self.handle_participants_list()
            elif path == '/participants/new':
                self.handle_new_participant_form()
            elif path == '/participant/view':
                # View participant details
                if 'id' not in params:
                    self.send_error(400, 'Missing participant id')
                    return
                self.handle_participant_view(int(params['id'][0]))
            elif path == '/participant/edit':
                # Edit participant details
                if 'id' not in params:
                    self.send_error(400, 'Missing participant id')
                    return
                self.handle_edit_participant_form(int(params['id'][0]))
            elif path == '/participant/delete':
                if 'id' not in params:
                    self.send_error(400, 'Missing participant id')
                    return
                self.handle_delete_participant(int(params['id'][0]))
            elif path == '/summary':
                self.handle_summary()
            elif path == '/cancel_equivalences':
                self.handle_cancel_equivalences(params)
            elif path == '/group':
                if 'id' not in params:
                    self.send_error(400, 'Missing group id')
                    return
                self.handle_group_view(int(params['id'][0]))
            elif path == '/group/edit':
                if 'id' not in params:
                    self.send_error(400, 'Missing group id')
                    return
                self.handle_group_edit_form(int(params['id'][0]))
            elif path == '/group/delete':
                if 'id' not in params:
                    self.send_error(400, 'Missing group id')
                    return
                self.handle_group_delete(int(params['id'][0]))
            elif path == '/database/restore':
                self.handle_database_restore_confirm()
            elif path == '/project/edit':
                if 'id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_project_edit_form(int(params['id'][0]))
            elif path == '/project/personal_debts':
                if 'project_id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_personal_debts(int(params['project_id'][0]))
            elif path == '/project/add_resource':
                if 'project_id' not in params:
                    self.send_error(400, 'Missing project id')
                    return
                self.handle_add_resource_form(int(params['project_id'][0]))
            elif path == '/project/delete_resource':
                if 'id' not in params:
                    self.send_error(400, 'Missing resource id')
                    return
                self.handle_delete_resource(int(params['id'][0]))
            elif path == '/debt/delete':
                if 'id' not in params:
                    self.send_error(400, 'Missing debt id')
                    return
                self.handle_delete_debt(int(params['id'][0]))
            else:
                self.send_error(404, f'No handler for {path}')
        except Exception as exc:
            self.send_error(500, f'Internal server error: {exc}')

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length).decode('utf-8') if length > 0 else ''
        data = parse_post_body(body)

        # Login se procesa sin autenticación previa
        if path == '/login':
            try:
                self.handle_login_post(data)
            except Exception as exc:
                self.send_error(500, f'Internal server error: {exc}')
            return

        # Para todo lo demás, exigir que esté autenticado
        if not self.is_authenticated():
            self.redirect('/login')
            return

        if (path not in self.READONLY_ALLOWED_POST_PATHS) and (not self.has_write_access()):
            self.redirect_readonly()
            return

        try:
            if path == '/projects/new':
                self.handle_project_new_post(data)
            elif path == '/project/add_participant':
                self.handle_add_participant_post(data)
            elif path == '/logout':
                self.handle_logout_post(data)
            elif path == '/project/edit_participant':
                self.handle_edit_project_participant_post(data)
            elif path == '/project/add_expense':
                self.handle_add_expense_post(data)
            elif path == '/project/add_payment':
                self.handle_add_payment_post(data)
            elif path == '/debt/settle':
                self.handle_settle_debt_post(data)
            elif path == '/simplified/settle':
                self.handle_simplified_settle_post(data)
            elif path == '/participants/new':
                self.handle_new_participant_post(data)
            elif path == '/participant/edit':
                self.handle_edit_participant_post(data)
            elif path == '/expense/edit':
                self.handle_edit_expense_post(data)
            elif path == '/expense/restructure':
                self.handle_restructure_expense_post(data)
            elif path == '/payment/edit':
                self.handle_edit_payment_post(data)
            elif path == '/project/edit':
                self.handle_project_edit_post(data)
            elif path == '/group/edit':
                self.handle_group_edit_post(data)
            elif path == '/project/add_resource':
                self.handle_add_resource_post(data)
            elif path == '/personal_debt/create':
                self.handle_personal_debt_create_post(data)
            elif path == '/cancel_equivalences/cancel':
                self.handle_cancel_equivalence_cancel(data)
            elif path == '/cancel_equivalences/cancel_loop':
                self.handle_cancel_equivalence_cancel_loop(data)
            elif path == '/payment/create_debt_participant':
                self.handle_create_debt_participant_post(data)
            elif path == '/payment/create_debt_expense':
                self.handle_create_debt_expense_post(data)
            elif path == '/payment/settle_all':
                self.handle_payment_settle_all_post(data)
            elif path == '/payment/settle_beneficiary':
                self.handle_payment_settle_beneficiary_post(data)
            elif path == '/payment/assign_debt':
                self.handle_payment_assign_debt_post(data)
            elif path == '/database/restore':
                self.handle_database_restore_post(data)
            else:
                self.send_error(404, f'No handler for POST {path}')
        except Exception as exc:
            self.send_error(500, f'Internal server error: {exc}')

    # ---------- Handler methods ----------
    def handle_index(self) -> None:
        """Render the home page listing projects y, debajo, la tabla de participantes con saldos recibidos y adeudados (lo que le deben)."""
        conn = get_db_connection()
        # Proyectos: primero los que NO tienen grupo
        ungrouped_projects = conn.execute(
            "SELECT id, name, total_amount, currency, is_open, status FROM projects WHERE group_id IS NULL ORDER BY id"
        ).fetchall()
        # Grupos que tienen al menos un proyecto
        groups = conn.execute(
            "SELECT g.id, g.name FROM groups g WHERE EXISTS (SELECT 1 FROM projects p WHERE p.group_id = g.id) ORDER BY g.name"
        ).fetchall()

        participants = conn.execute(
            "SELECT id, name FROM participants ORDER BY name"
        ).fetchall()

        # Ingresos saldados (excluyendo reimbursements de expense)
        settlements = conn.execute(
            "SELECT ds.amount AS amt, pr.currency AS curr, d.to_participant_id AS to_id, d.from_participant_id AS from_id, d.type AS dtype "
            "FROM debt_settlements ds "
            "JOIN debts d ON ds.debt_id = d.id "
            "JOIN projects pr ON d.project_id = pr.id"
        ).fetchall()

        # Deudas pendientes: para saber cuánto le deben a cada participante (otros le deben = to_participant_id)
        debts = conn.execute(
            "SELECT d.amount, d.settled_amount, pr.currency AS curr, d.from_participant_id AS from_id, d.to_participant_id AS to_id "
            "FROM debts d JOIN projects pr ON d.project_id = pr.id"
        ).fetchall()
        conn.close()

        # Acumular recibido por participante por moneda (excluyendo expense)
        received_usd, received_ars = {}, {}
        for s in settlements:
            if s['dtype'] == 'expense':
                continue
            if s['dtype'] == 'personal':
                # resta al deudor, suma al acreedor
                if s['curr'] == 'USD':
                    received_usd[s['to_id']] = received_usd.get(s['to_id'], 0.0) + float(s['amt'])
                    received_usd[s['from_id']] = received_usd.get(s['from_id'], 0.0) - float(s['amt'])
                elif s['curr'] == 'ARS':
                    received_ars[s['to_id']] = received_ars.get(s['to_id'], 0.0) + float(s['amt'])
                    received_ars[s['from_id']] = received_ars.get(s['from_id'], 0.0) - float(s['amt'])
            else:
                if s['curr'] == 'USD':
                    received_usd[s['to_id']] = received_usd.get(s['to_id'], 0.0) + float(s['amt'])
                elif s['curr'] == 'ARS':
                    received_ars[s['to_id']] = received_ars.get(s['to_id'], 0.0) + float(s['amt'])


        # Lo que LE DEBEN (pendiente) al participante
        owed_to_usd, owed_to_ars = {}, {}
        for d in debts:
            pending = d['amount'] - d['settled_amount']
            if pending <= 1e-9:
                continue
            tid = d['to_id']  # <<-- clave: a quién le deben
            if d['curr'] == 'USD':
                owed_to_usd[tid] = owed_to_usd.get(tid, 0.0) + pending
            elif d['curr'] == 'ARS':
                owed_to_ars[tid] = owed_to_ars.get(tid, 0.0) + pending

        # Ordenamiento por total recibido convertido a USD
        rate = fetch_usd_ars_official_rate()
        def total_received_usd(pid: int) -> float:
            usd = received_usd.get(pid, 0.0)
            ars = received_ars.get(pid, 0.0)
            if rate and rate > 0:
                return usd + (ars / rate)
            return usd

        participants_sorted = sorted(participants, key=lambda p: total_received_usd(p['id']), reverse=True)

        body_parts = []
        body_parts.append("<h1>TOXI Finanzas</h1>")
        write_access = self.has_write_access()
        if not self.has_write_access():
            body_parts.append(
                "<p class='status-yellow' style='padding:10px;border-radius:4px;'>"
                "Estás en modo invitado: puedes navegar todo el contenido, pero las acciones que modifican datos están deshabilitadas."
                "</p>"
            )

        # --------- Proyectos + Grupos ----------
        body_parts.append("<h2>Proyectos</h2>")
        if write_access:
            body_parts.append('<a class="button" href="/projects/new">Crear nuevo proyecto</a>')
        else:
            body_parts.append('<span class="button disabled" title="Disponible solo para administradores">Crear nuevo proyecto</span>')
        body_parts.append('<p style="margin-top:6px;">En esta tabla se muestran primero los proyectos sin grupo y, luego, los grupos (como filas) con un botón para verlos.</p>')

        if not ungrouped_projects and not groups:
            body_parts.append('<p>No hay proyectos.</p>')
        else:
            body_parts.append('<table><tr><th>ID</th><th>Nombre</th><th>Monto total</th><th>Moneda</th><th>Estado</th><th>Acciones</th></tr>')
            # Proyectos sin grupo (filas normales, con botón Editar)
            for proj in ungrouped_projects:
                status = proj.get('status', 'open_collecting')
                if status == 'open_collecting':
                    state = 'Abierto - Faltan pagos'
                    row_class = 'status-yellow'
                elif status == 'open_ready':
                    state = 'Abierto - Listo para saldar'
                    row_class = 'status-blue'
                elif status == 'closed_settle':
                    state = 'Cerrado - Listo para saldar'
                    row_class = 'status-blue'
                elif status == 'finished':
                    state = 'Finalizado'
                    row_class = 'status-green'
                else:
                    state = html.escape(str(status))
                    row_class = ''

                actions = [
                    f"<a class='button' href='/project?id={proj['id']}'>Ver</a>",
                ]
                if write_access:
                    actions.append(f"<a class='button' href='/project/edit?id={proj['id']}'>Editar</a>")
                    if status in ('open_collecting', 'open_ready'):
                        actions.append(
                            f"<a class='button' href='/project/close?id={proj['id']}' onclick=\"return confirm('¿Cerrar el proyecto? No podrás agregar nuevos pagos o gastos, pero sí saldar deudas pendientes.');\">Cerrar</a>"
                        )
                    elif status in ('closed_settle',):
                        actions.append(f"<a class='button' href='/project/open?id={proj['id']}'>Abrir</a>")
                    actions.append(
                        f"<a class='button' href='/project/delete?id={proj['id']}' onclick=\"return confirm('¿Eliminar proyecto? Esta acción no se puede deshacer.');\">Eliminar</a>"
                    )
                else:
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Editar</span>")
                    if status in ('open_collecting', 'open_ready'):
                        actions.append("<span class='button disabled' title='Disponible solo para administradores'>Cerrar</span>")
                    elif status in ('closed_settle',):
                        actions.append("<span class='button disabled' title='Disponible solo para administradores'>Abrir</span>")
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Eliminar</span>")

                body_parts.append(
                    f"<tr class='{row_class}'>"
                    f"<td>{proj['id']}</td>"
                    f"<td>{html.escape(proj['name'])}</td>"
                    f"<td>{format_currency(proj['total_amount'], proj['currency'])}</td>"
                    f"<td>{html.escape(proj['currency'])}</td>"
                    f"<td>{state}</td>"
                    f"<td>{' '.join(actions)}</td></tr>"
                )

            # Filas "grupo" (como si fueran proyectos) con totales si todas las monedas coinciden
            for g in groups:
                # Calcular moneda y total del grupo (solo si todos los proyectos comparten la misma moneda)
                conn_g = get_db_connection()
                stats = conn_g.execute(
                    "SELECT COUNT(DISTINCT currency) AS dc, SUM(total_amount) AS tot, MIN(currency) AS curr "
                    "FROM projects WHERE group_id = ?",
                    (g['id'],)
                ).fetchone()
                conn_g.close()

                if stats and stats['dc'] == 1 and stats['curr'] is not None:
                    group_currency = stats['curr']
                    group_total = stats['tot'] or 0.0
                    total_cell = format_currency(group_total, group_currency)
                    currency_cell = html.escape(group_currency)
                else:
                    total_cell = "—"
                    currency_cell = "—"

                actions = [
                    f"<a class='button' href='/group?id={g['id']}'>Ver grupo</a>",
                ]
                if write_access:
                    actions.append(f"<a class='button' href='/group/edit?id={g['id']}'>Editar grupo</a>")
                    actions.append(
                        f"<a class='button' href='/group/delete?id={g['id']}' onclick=\"return confirm('¿Eliminar grupo? Los proyectos NO se eliminarán, solo quedarán sin grupo.');\">Eliminar grupo</a>"
                    )
                else:
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Editar grupo</span>")
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Eliminar grupo</span>")

                body_parts.append(
                    f"<tr class='status-blue'>"
                    f"<td>G-{g['id']}</td>"
                    f"<td>{html.escape(g['name'])}</td>"
                    f"<td>{total_cell}</td>"
                    f"<td>{currency_cell}</td>"
                    f"<td>Grupo</td>"
                    f"<td>{' '.join(actions)}</td></tr>"
                )
            body_parts.append('</table>')

        # --------- Participantes ----------
        body_parts.append("<h2>Participantes</h2>")
        body_parts.append('<a class="button" href="/participants">Gestionar participantes</a>')

        if not participants:
            body_parts.append('<p>No hay participantes.</p>')
        else:
            body_parts.append('<table><tr><th>Nombre</th><th>Saldo recibido (USD)</th><th>Saldo recibido (ARS)</th><th>Saldo adeudado (USD)</th><th>Saldo adeudado (ARS)</th></tr>')
            for p in participants_sorted:
                pid = p['id']
                rec_usd = received_usd.get(pid, 0.0)
                rec_ars = received_ars.get(pid, 0.0)
                owe_usd = owed_to_usd.get(pid, 0.0)
                owe_ars = owed_to_ars.get(pid, 0.0)
                body_parts.append(
                    f"<tr>"
                    f"<td><a href='/participant/view?id={pid}'>{html.escape(p['name'])}</a></td>"
                    f"<td>{format_currency(rec_usd, 'USD')}</td>"
                    f"<td>{format_currency(rec_ars, 'ARS')}</td>"
                    f"<td>{format_currency(owe_usd, 'USD')}</td>"
                    f"<td>{format_currency(owe_ars, 'ARS')}</td>"
                    f"</tr>"
                )
            body_parts.append('</table>')

        body_parts.append(
            '<p><a class="button" href="/summary">Resumen global</a> '
            '<a class="button" href="/cancel_equivalences">Cancelar equivalencias</a></p>'
        )
        
        # Información sobre el estado del email
        if EMAIL_ENABLED:
            body_parts.append("<p style='font-size:12px;color:#28a745;padding:8px;background:#d4edda;border-radius:4px;'>✓ Notificaciones por email habilitadas</p>")
        else:
            body_parts.append("<p style='font-size:12px;color:#856404;padding:8px;background:#fff3cd;border-radius:4px;'>ℹ Notificaciones por email deshabilitadas (opcional)</p>")
        
        if self.has_write_access():
            buttons_html = (
                '<a class="button" href="/database/restore">Deshacer cambios</a> '
                '<a class="button" href="/logout">Cerrar sesión</a>'
            )
        else:
            buttons_html = (
                '<span class="button disabled" title="Disponible solo para administradores">Deshacer cambios</span> '
                '<a class="button" href="/logout">Cerrar sesión</a>'
            )
        body_parts.append(f'<p>{buttons_html}</p>')
        body = '\n'.join(body_parts)
        self.respond('Inicio', body)


    def handle_cancel_equivalences(self, params: Dict[str, List[str]]) -> None:
        """Renderiza la página para cancelar deudas equivalentes."""
        exchange_rate_value: Optional[float] = None
        exchange_rate_input = (params.get('exchange_rate') or [''])[0].strip()
        exchange_rate_display = exchange_rate_input
        rate_error: Optional[str] = None

        if exchange_rate_input:
            try:
                exchange_rate_value = float(exchange_rate_input)
                if exchange_rate_value <= 0:
                    raise ValueError
            except Exception:
                rate_error = 'Tipo de cambio inválido. Ingresa un número mayor que cero.'
                exchange_rate_value = None

        second_order_input_raw = (params.get('second_order') or [''])[0]
        second_order_enabled = second_order_input_raw.strip().lower() in ('yes', 'on', 'true', '1')
        second_order_checked_attr = "checked" if second_order_enabled else ""
        second_order_query_value = 'yes' if second_order_enabled else 'no'

        status = (params.get('status') or [''])[0]
        message = (params.get('msg') or [''])[0] if 'msg' in params else ''
        success_message = message if status == 'success' and message else None
        error_message = rate_error or (message if status == 'error' and message else None)

        same_pairs, cross_pairs, participants, same_loops_raw, cross_loops_raw = self.get_cancelable_debt_pairs()
        write_access = self.has_write_access()
        same_pairs.sort(key=lambda p: p['debt_a']['pending'] + p['debt_b']['pending'], reverse=True)

        same_loops_display: List[Dict[str, Any]] = []
        if second_order_enabled:
            for entry in same_loops_raw:
                debts_loop = entry.get('debts') or []
                if not debts_loop:
                    continue
                min_pending = min(d['pending'] for d in debts_loop)
                total_pending = sum(d['pending'] for d in debts_loop)
                same_loops_display.append({
                    'currency': entry.get('currency', ''),
                    'debts': debts_loop,
                    'min_pending': min_pending,
                    'total_pending': total_pending
                })
            same_loops_display.sort(key=lambda item: item['total_pending'], reverse=True)

        cross_loops_display: List[Dict[str, Any]] = []
        if second_order_enabled and exchange_rate_value:
            for entry in cross_loops_raw:
                debts_loop = entry.get('debts') or []
                if not debts_loop:
                    continue
                base_amounts: List[float] = []
                for debt in debts_loop:
                    pending = debt['pending']
                    base_amounts.append(pending * exchange_rate_value if debt['currency'] == 'USD' else pending)
                if not base_amounts:
                    continue
                min_base = min(base_amounts)
                settle_amounts: List[float] = []
                for debt in debts_loop:
                    if debt['currency'] == 'USD':
                        settle_amt = min_base / exchange_rate_value if exchange_rate_value else 0.0
                    else:
                        settle_amt = min_base
                    settle_amounts.append(min(settle_amt, debt['pending']))
                total_base = sum(base_amounts)
                cross_loops_display.append({
                    'debts': debts_loop,
                    'min_base': min_base,
                    'total_base': total_base,
                    'settle_amounts': settle_amounts,
                    'base_amounts': base_amounts
                })
            cross_loops_display.sort(key=lambda item: item['total_base'], reverse=True)

        def convert(amount: float, from_currency: str, to_currency: str, rate: float) -> float:
            if from_currency == to_currency:
                return amount
            if from_currency == 'USD' and to_currency == 'ARS':
                return amount * rate
            if from_currency == 'ARS' and to_currency == 'USD':
                return amount / rate if rate else 0.0
            return amount

        enriched_cross_pairs: List[Dict[str, Any]] = []
        if exchange_rate_value:
            for pair in cross_pairs:
                debt_a = pair['debt_a']
                debt_b = pair['debt_b']
                currency_a = debt_a['currency']
                currency_b = debt_b['currency']
                if {currency_a, currency_b} != {'USD', 'ARS'}:
                    continue
                pending_a = debt_a['pending']
                pending_b = debt_b['pending']
                amount_a_base = pending_a * exchange_rate_value if currency_a == 'USD' else pending_a
                amount_b_base = pending_b * exchange_rate_value if currency_b == 'USD' else pending_b
                enriched_cross_pairs.append({
                    **pair,
                    'amount_a_base': amount_a_base,
                    'amount_b_base': amount_b_base,
                    'equiv_a_to_b': convert(pending_a, currency_a, currency_b, exchange_rate_value),
                    'equiv_b_to_a': convert(pending_b, currency_b, currency_a, exchange_rate_value),
                    'total_base': amount_a_base + amount_b_base,
                })
            enriched_cross_pairs.sort(key=lambda p: p['total_base'], reverse=True)

        type_labels = {
            'comp': 'Compensación',
            'fixed': 'Fijo',
            'variable': 'Variable',
            'equitable': 'Equitativo',
            'expense': 'Reembolso de gasto',
            'personal': 'Personal'
        }

        def debt_detail(debt: Dict[str, Any]) -> str:
            label = type_labels.get(debt['type'], debt['type'])
            extras: List[str] = [html.escape(debt['project_name'])]
            if debt.get('payment_id'):
                extras.append(f"Pago #{debt['payment_id']}")
            if debt.get('expense_id'):
                extras.append(f"Gasto #{debt['expense_id']}")
            extras.append(label)
            return ' · '.join(extras)

        body_parts: List[str] = []
        body_parts.append('<h1>Cancelación de equivalencias</h1>')
        body_parts.append('<p>Identifica pares de deudas donde dos personas se deben mutuamente y cancélalas en un solo paso.</p>')
        if success_message:
            body_parts.append(f"<p class='success'>✓ {html.escape(success_message)}</p>")
        if error_message:
            body_parts.append(f"<p class='error'>⚠ {html.escape(error_message)}</p>")

        body_parts.append(
            "<form method='get' action='/cancel_equivalences' "
            "style='display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin:16px 0;'>"
            "<label for='exchange_rate_top' style='font-weight:bold;'>ARS por 1 USD:</label>"
            f"<input type='number' step='0.0001' min='0' id='exchange_rate_top' name='exchange_rate' value='{html.escape(exchange_rate_display, quote=True)}' style='width:160px;'>"
            f"<label style='display:flex;align-items:center;gap:6px;'><input type='checkbox' name='second_order' value='yes' {second_order_checked_attr}> Incluir cancelaciones de segundo orden</label>"
            "<input type='submit' value='Actualizar'>"
            "</form>"
        )

        if second_order_enabled:
            body_parts.append("<p style='margin:0 0 16px 0;'>Los ciclos detectados permiten cancelar deudas en cadenas de tres o más personas sin crear nuevas obligaciones.</p>")
        else:
            body_parts.append("<p style='margin:0 0 16px 0;font-size:13px;color:#555;'>Marca la casilla anterior para incluir cancelaciones de segundo orden (ciclos de tres o más personas).</p>")

        body_parts.append('<h2>Deudas en la misma moneda</h2>')
        if not same_pairs:
            body_parts.append('<p>No se encontraron deudas cancelables en la misma moneda.</p>')
        else:
            body_parts.append('<table><tr>'
                              '<th>Deudor mayor</th><th>Detalle</th>'
                              '<th>Deudor menor</th><th>Detalle</th>'
                              '<th>Total combinado</th><th>Acción</th>'
                              '</tr>')
            for pair in same_pairs:
                debt_a = pair['debt_a']
                debt_b = pair['debt_b']
                pending_a = debt_a['pending']
                pending_b = debt_b['pending']
                currency = debt_a['currency']

                if pending_a >= pending_b:
                    major_debt, minor_debt = debt_a, debt_b
                else:
                    major_debt, minor_debt = debt_b, debt_a

                major_debtor = participants[major_debt['from_participant_id']]
                minor_debtor = participants[minor_debt['from_participant_id']]
                major_creditor = participants[major_debt['to_participant_id']]
                minor_creditor = participants[minor_debt['to_participant_id']]

                total_pair = pending_a + pending_b

                if write_access:
                    form_lines = ["<form method='post' action='/cancel_equivalences/cancel' style='margin:0;' onsubmit=\"return confirm('¿Confirmas la acción?');\">",
                                  f"<input type='hidden' name='debt_a_id' value='{debt_a['id']}'>",
                                  f"<input type='hidden' name='debt_b_id' value='{debt_b['id']}'>",
                                  "<input type='hidden' name='mode' value='same'>",
                                  f"<input type='hidden' name='exchange_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                                  f"<input type='hidden' name='return_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                                  f"<input type='hidden' name='return_second_order' value='{second_order_query_value}'>"]
                    if EMAIL_ENABLED:
                        form_lines.append("<label style='font-size:12px;margin-right:6px;'><input type='checkbox' name='send_email' value='yes'> Notificar</label>")
                    form_lines.append("<input type='submit' value='Cancelar'>")
                    form_lines.append("</form>")
                    action_html = ''.join(form_lines)
                else:
                    action_html = "<span class='button disabled' title='Disponible solo para administradores'>Cancelar</span>"

                body_parts.append(
                    '<tr>'
                    f"<td>{html.escape(major_debtor['name'])}</td>"
                    f"<td>{format_currency(major_debt['pending'], currency)} → {html.escape(major_creditor['name'])}<br><small>{debt_detail(major_debt)}</small></td>"
                    f"<td>{html.escape(minor_debtor['name'])}</td>"
                    f"<td>{format_currency(minor_debt['pending'], currency)} → {html.escape(minor_creditor['name'])}<br><small>{debt_detail(minor_debt)}</small></td>"
                    f"<td>{format_currency(total_pair, currency)}</td>"
                    f"<td>{action_html}</td>"
                    '</tr>'
                )
            body_parts.append('</table>')

        if second_order_enabled:
            body_parts.append('<h3>Cancelaciones de segundo orden (misma moneda)</h3>')
            if not same_loops_display:
                body_parts.append('<p>No se detectaron ciclos en la misma moneda.</p>')
            else:
                body_parts.append('<table><tr><th>Ciclo</th><th>Monto a cancelar</th><th>Acción</th></tr>')
                for loop in same_loops_display:
                    debts_loop = loop['debts']
                    currency = loop['currency'] or (debts_loop[0]['currency'] if debts_loop else '')
                    path_items: List[str] = []
                    for debt in debts_loop:
                        from_part = participants[debt['from_participant_id']]
                        to_part = participants[debt['to_participant_id']]
                        path_items.append(
                            f"<li>{html.escape(from_part['name'])} → {html.escape(to_part['name'])} "
                            f"({format_currency(debt['pending'], debt['currency'])})<br><small>{debt_detail(debt)}</small></li>"
                        )
                    loop_list_html = "<ul style='margin:0;padding-left:18px;'>" + ''.join(path_items) + "</ul>"
                    if write_access:
                        form_lines = ["<form method='post' action='/cancel_equivalences/cancel_loop' style='margin:0;' onsubmit=\"return confirm('¿Confirmas la cancelación de este ciclo de deudas?');\">",
                                      "<input type='hidden' name='loop_mode' value='same'>",
                                      f"<input type='hidden' name='loop_ids' value='{','.join(str(d['id']) for d in debts_loop)}'>",
                                      f"<input type='hidden' name='exchange_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                                      f"<input type='hidden' name='return_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                                      f"<input type='hidden' name='return_second_order' value='{second_order_query_value}'>"]
                        if EMAIL_ENABLED:
                            form_lines.append("<label style='font-size:12px;margin-right:6px;'><input type='checkbox' name='send_email' value='yes'> Notificar</label>")
                        form_lines.append("<input type='submit' value='Cancelar ciclo'>")
                        form_lines.append("</form>")
                        action_cell = ''.join(form_lines)
                    else:
                        action_cell = "<span class='button disabled' title='Disponible solo para administradores'>Cancelar ciclo</span>"
                    body_parts.append(
                        '<tr>'
                        f"<td>{loop_list_html}</td>"
                        f"<td>{format_currency(loop['min_pending'], currency)}</td>"
                        f"<td>{action_cell}</td>"
                        '</tr>'
                    )
                body_parts.append('</table>')

        body_parts.append('<h2>Deudas entre monedas distintas (USD ↔ ARS)</h2>')
        if exchange_rate_value:
            body_parts.append(f"<p style='margin:0 0 12px 0;'>Tipo de cambio utilizado: {exchange_rate_value:.4f} ARS por USD.</p>")
        else:
            body_parts.append('<p style="margin:0 0 12px 0;">Ingresa un tipo de cambio en el formulario superior para identificar pares USD ↔ ARS equivalentes.</p>')

        if exchange_rate_value and not enriched_cross_pairs:
            body_parts.append('<p>No se encontraron deudas cancelables entre monedas distintas con el tipo de cambio ingresado.</p>')
        elif exchange_rate_value:
            body_parts.append('<table><tr>'
                              '<th>Deudor mayor</th><th>Detalle</th>'
                              '<th>Deudor menor</th><th>Detalle</th>'
                              '<th>Total combinado (ARS)</th><th>Acción</th>'
                              '</tr>')
            for pair in enriched_cross_pairs:
                debt_a = pair['debt_a']
                debt_b = pair['debt_b']
                amount_a_base = pair['amount_a_base']
                amount_b_base = pair['amount_b_base']

                if amount_a_base >= amount_b_base:
                    major_debt, minor_debt = debt_a, debt_b
                    major_equiv = pair['equiv_a_to_b']
                    minor_equiv = pair['equiv_b_to_a']
                else:
                    major_debt, minor_debt = debt_b, debt_a
                    major_equiv = pair['equiv_b_to_a']
                    minor_equiv = pair['equiv_a_to_b']

                major_debtor = participants[major_debt['from_participant_id']]
                minor_debtor = participants[minor_debt['from_participant_id']]
                major_creditor = participants[major_debt['to_participant_id']]
                minor_creditor = participants[minor_debt['to_participant_id']]

                if write_access:
                    form_lines = ["<form method='post' action='/cancel_equivalences/cancel' style='margin:0;' onsubmit=\"return confirm('¿Confirmas la cancelación de estas deudas equivalentes?');\">",
                                  f"<input type='hidden' name='debt_a_id' value='{debt_a['id']}'>",
                                  f"<input type='hidden' name='debt_b_id' value='{debt_b['id']}'>",
                                  "<input type='hidden' name='mode' value='cross'>",
                                  f"<input type='hidden' name='exchange_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                                  f"<input type='hidden' name='return_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                                  f"<input type='hidden' name='return_second_order' value='{second_order_query_value}'>"]
                    if EMAIL_ENABLED:
                        form_lines.append("<label style='font-size:12px;margin-right:6px;'><input type='checkbox' name='send_email' value='yes'> Notificar</label>")
                    form_lines.append("<input type='submit' value='Cancelar'>")
                    form_lines.append("</form>")
                    action_html = ''.join(form_lines)
                else:
                    action_html = "<span class='button disabled' title='Disponible solo para administradores'>Cancelar</span>"

                equiv_major = format_currency(major_equiv, minor_debt['currency'])
                equiv_minor = format_currency(minor_equiv, major_debt['currency'])

                body_parts.append(
                    '<tr>'
                    f"<td>{html.escape(major_debtor['name'])}</td>"
                    f"<td>{format_currency(major_debt['pending'], major_debt['currency'])} → {html.escape(major_creditor['name'])}<br><small>{debt_detail(major_debt)} · Equiv.: {equiv_major}</small></td>"
                    f"<td>{html.escape(minor_debtor['name'])}</td>"
                    f"<td>{format_currency(minor_debt['pending'], minor_debt['currency'])} → {html.escape(minor_creditor['name'])}<br><small>{debt_detail(minor_debt)} · Equiv.: {equiv_minor}</small></td>"
                    f"<td>{format_currency(pair['total_base'], 'ARS')}</td>"
                    f"<td>{action_html}</td>"
                    '</tr>'
                )
            body_parts.append('</table>')
        elif not exchange_rate_value:
            # Mensaje ya mostrado arriba, no se genera tabla
            pass

        if second_order_enabled:
            body_parts.append('<h3>Cancelaciones de segundo orden (USD ↔ ARS)</h3>')
            if not exchange_rate_value:
                body_parts.append('<p>Ingresa un tipo de cambio válido y presiona "Actualizar" para evaluar ciclos entre monedas.</p>')
            elif not cross_loops_display:
                body_parts.append('<p>No se detectaron ciclos entre USD y ARS con el tipo de cambio indicado.</p>')
            else:
                body_parts.append('<table><tr><th>Ciclo</th><th>Monto base a cancelar</th><th>Acción</th></tr>')
                for loop in cross_loops_display:
                    debts_loop = loop['debts']
                    settle_amounts = loop['settle_amounts']
                    base_amounts = loop['base_amounts']
                    items: List[str] = []
                    for debt, settle_amt, base_amt in zip(debts_loop, settle_amounts, base_amounts):
                        from_part = participants[debt['from_participant_id']]
                        to_part = participants[debt['to_participant_id']]
                        base_label = 'ARS' if debt['currency'] == 'ARS' else 'ARS (convertido)'
                        items.append(
                            "<li>" +
                            f"{html.escape(from_part['name'])} → {html.escape(to_part['name'])} "
                            f"({format_currency(debt['pending'], debt['currency'])})" +
                            f"<br><small>Aplicado: {format_currency(settle_amt, debt['currency'])} · Base: {format_currency(base_amt, 'ARS')} {base_label} · {debt_detail(debt)}</small>" +
                            "</li>"
                        )
                    loop_list_html = "<ul style='margin:0;padding-left:18px;'>" + ''.join(items) + "</ul>"
                    if write_access:
                        form_lines = [
                            "<form method='post' action='/cancel_equivalences/cancel_loop' style='margin:0;'>",
                            "<input type='hidden' name='loop_mode' value='cross'>",
                            f"<input type='hidden' name='loop_ids' value='{','.join(str(d['id']) for d in debts_loop)}'>",
                            f"<input type='hidden' name='exchange_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                            f"<input type='hidden' name='return_rate' value='{html.escape(exchange_rate_display, quote=True)}'>",
                            f"<input type='hidden' name='return_second_order' value='{second_order_query_value}'>"
                        ]
                        if EMAIL_ENABLED:
                            form_lines.append("<label style='font-size:12px;margin-right:6px;'><input type='checkbox' name='send_email' value='yes'> Notificar</label>")
                        form_lines.append("<input type='submit' value='Cancelar ciclo'>")
                        form_lines.append("</form>")
                        action_cell = ''.join(form_lines)
                    else:
                        action_cell = "<span class='button disabled' title='Disponible solo para administradores'>Cancelar ciclo</span>"
                    body_parts.append(
                        '<tr>'
                        f"<td>{loop_list_html}</td>"
                        f"<td>{format_currency(loop['min_base'], 'ARS')}</td>"
                        f"<td>{action_cell}</td>"
                        '</tr>'
                    )
                body_parts.append('</table>')

        body_parts.append('<p><a class="button" href="/">Volver al inicio</a></p>')
        self.respond('Cancelación de equivalencias', '\n'.join(body_parts))


    def get_cancelable_debt_pairs(self) -> Tuple[
        List[Dict[str, Any]],
        List[Dict[str, Any]],
        Dict[int, Dict[str, Any]],
        List[Dict[str, Any]],
        List[Dict[str, Any]]
    ]:
        """Devuelve pares de deudas pendientes y ciclos cancelables."""
        conn = get_db_connection()
        participants = {}
        for row in conn.execute("SELECT id, name, email, alias FROM participants"):
            row_dict = dict(row)
            participants[row_dict['id']] = {
                'id': row_dict['id'],
                'name': row_dict['name'],
                'email': row_dict.get('email'),
                'alias': row_dict.get('alias')
            }

        debts = conn.execute(
            "SELECT d.id, d.project_id, d.payment_id, d.expense_id, d.from_participant_id, d.to_participant_id, "
            "d.amount, d.settled_amount, d.type, pr.currency, pr.name AS project_name "
            "FROM debts d JOIN projects pr ON d.project_id = pr.id "
            "WHERE d.amount > d.settled_amount AND d.from_participant_id != d.to_participant_id"
        ).fetchall()
        conn.close()

        eps = 1e-9
        debts_by_pair: Dict[Tuple[int, int], Dict[str, Dict[str, List[Dict[str, Any]]]]] = {}
        normalized_debts: List[Dict[str, Any]] = []

        for row in debts:
            row_dict = dict(row)
            pending = float(row_dict['amount']) - float(row_dict['settled_amount'] or 0.0)
            if pending <= eps:
                continue
            row_dict['pending'] = pending
            # Guardar copia normalizada para posteriores cálculos de ciclos
            normalized_debts.append(row_dict)
            from_id = row_dict['from_participant_id']
            to_id = row_dict['to_participant_id']
            a_id, b_id = sorted((from_id, to_id))
            key = (a_id, b_id)
            entry = debts_by_pair.setdefault(key, {})
            currency = row_dict['currency']
            currency_entry = entry.setdefault(currency, {'ab': [], 'ba': []})
            direction = 'ab' if from_id == a_id else 'ba'
            currency_entry[direction].append(row_dict)

        same_currency_pairs: List[Dict[str, Any]] = []
        cross_currency_pairs: List[Dict[str, Any]] = []

        for key, currency_map in debts_by_pair.items():
            a_id, b_id = key
            for currency, data in currency_map.items():
                ab_list = data.get('ab', [])
                ba_list = data.get('ba', [])
                if not ab_list or not ba_list:
                    continue
                for debt_ab in ab_list:
                    for debt_ba in ba_list:
                        same_currency_pairs.append({
                            'pair_key': key,
                            'debt_a': debt_ab,
                            'debt_b': debt_ba
                        })

            currencies = list(currency_map.keys())
            for c1 in currencies:
                ab_list = currency_map[c1].get('ab', [])
                if not ab_list:
                    continue
                for c2 in currencies:
                    if c1 == c2:
                        continue
                    ba_list = currency_map[c2].get('ba', [])
                    if not ba_list:
                        continue
                    if {c1, c2} != {'USD', 'ARS'}:
                        continue
                    for debt_ab in ab_list:
                        for debt_ba in ba_list:
                            cross_currency_pairs.append({
                                'pair_key': key,
                                'debt_a': debt_ab,
                                'debt_b': debt_ba
                            })

        same_loops, cross_loops = self.compute_debt_loops(normalized_debts)

        return same_currency_pairs, cross_currency_pairs, participants, same_loops, cross_loops


    def compute_debt_loops(self, debts: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Encuentra ciclos simples de deudas pendientes.

        Devuelve dos listas:
        - Ciclos en una misma moneda.
        - Ciclos mixtos USD/ARS (necesitan tipo de cambio para montos).
        """
        if not debts:
            return [], []

        debts_by_currency: Dict[str, List[Dict[str, Any]]] = {}
        for debt in debts:
            debts_by_currency.setdefault(debt['currency'], []).append(debt)

        same_currency_loops: List[Dict[str, Any]] = []
        for currency, currency_debts in debts_by_currency.items():
            loops = self._find_cycles_in_debts(currency_debts)
            for loop in loops:
                if len(loop) >= 3:
                    same_currency_loops.append({'currency': currency, 'debts': loop})

        usd_ars_debts = [d for d in debts if d['currency'] in ('USD', 'ARS')]
        mixed_loops_raw = self._find_cycles_in_debts(usd_ars_debts)
        cross_currency_loops: List[Dict[str, Any]] = []
        for loop in mixed_loops_raw:
            currencies = {d['currency'] for d in loop}
            if len(loop) >= 3 and 'USD' in currencies and 'ARS' in currencies:
                cross_currency_loops.append({'debts': loop, 'currencies': currencies})

        return same_currency_loops, cross_currency_loops


    def _find_cycles_in_debts(self, debts: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
        """Detecta ciclos simples usando búsqueda DFS con deduplicación."""
        if not debts:
            return []

        adjacency: Dict[int, List[Dict[str, Any]]] = {}
        for debt in debts:
            adjacency.setdefault(debt['from_participant_id'], []).append(debt)

        seen_signatures: set = set()
        cycles: List[List[Dict[str, Any]]] = []

        def canonical_cycle(ids: List[int]) -> Tuple[int, ...]:
            if not ids:
                return tuple()
            n = len(ids)
            sequences = [tuple(ids[i:] + ids[:i]) for i in range(n)]
            reversed_ids = list(reversed(ids))
            sequences.extend(tuple(reversed_ids[i:] + reversed_ids[:i]) for i in range(n))
            return min(sequences)

        def dfs(start: int, current: int, path_nodes: List[int], path_edges: List[Dict[str, Any]]) -> None:
            neighbours = adjacency.get(current, [])
            if not neighbours:
                return
            for debt in neighbours:
                to_id = debt['to_participant_id']
                if to_id == start:
                    if len(path_edges) >= 2:
                        cycle_edges = path_edges + [debt]
                        if len(cycle_edges) >= 3:
                            ids_seq = [edge['id'] for edge in cycle_edges]
                            signature = canonical_cycle(ids_seq)
                            if signature not in seen_signatures:
                                seen_signatures.add(signature)
                                cycles.append(list(cycle_edges))
                    continue
                if to_id in path_nodes:
                    continue
                dfs(start, to_id, path_nodes + [to_id], path_edges + [debt])

        for start_node in adjacency.keys():
            dfs(start_node, start_node, [start_node], [])

        return cycles


    def handle_cancel_equivalence_cancel(self, data: Dict[str, Any]) -> None:
        """Procesa la cancelación de un par de deudas equivalentes."""
        import urllib.parse as _u

        def redirect_with(status: str, msg: str, keep_rate: Optional[str], keep_second_order: Optional[str]) -> None:
            query = f"/cancel_equivalences?status={status}"
            if keep_rate:
                query += f"&exchange_rate={_u.quote_plus(keep_rate)}"
            if keep_second_order and keep_second_order.lower() in ('yes', 'true', '1'):
                query += "&second_order=yes"
            if msg:
                query += f"&msg={_u.quote_plus(msg)}"
            self.redirect(query)

        try:
            debt_a_id = int(data.get('debt_a_id'))
            debt_b_id = int(data.get('debt_b_id'))
        except Exception:
            redirect_with('error', 'Parámetros inválidos.', data.get('return_rate', '').strip(), (data.get('return_second_order') or '').strip())
            return

        if debt_a_id == debt_b_id:
            redirect_with('error', 'Las deudas deben ser distintas.', data.get('return_rate', '').strip(), (data.get('return_second_order') or '').strip())
            return

        rate_param = (data.get('exchange_rate') or '').strip()
        return_rate = (data.get('return_rate') or '').strip()
        return_second_order = (data.get('return_second_order') or '').strip()
        send_email = data.get('send_email') == 'yes'
        exchange_rate_value: Optional[float] = None

        if rate_param:
            try:
                exchange_rate_value = float(rate_param)
                if exchange_rate_value <= 0:
                    raise ValueError
            except Exception:
                redirect_with('error', 'Tipo de cambio inválido.', return_rate, return_second_order)
                return

        eps = 1e-9
        participants_map: Dict[int, Dict[str, Any]] = {}
        settlements_to_apply: List[Dict[str, Any]] = []
        affected_projects = set()

        conn = get_db_connection()
        try:
            rows = conn.execute(
                "SELECT d.*, pr.currency, pr.name AS project_name "
                "FROM debts d JOIN projects pr ON d.project_id = pr.id "
                "WHERE d.id IN (?, ?)",
                (debt_a_id, debt_b_id)
            ).fetchall()
            if len(rows) != 2:
                redirect_with('error', 'No se encontraron ambas deudas.', return_rate, return_second_order)
                return

            debt_map = {row['id']: dict(row) for row in rows}
            debt1 = debt_map.get(debt_a_id)
            debt2 = debt_map.get(debt_b_id)
            if not debt1 or not debt2:
                redirect_with('error', 'No se pudieron cargar las deudas.', return_rate, return_second_order)
                return

            pending1 = float(debt1['amount']) - float(debt1['settled_amount'] or 0.0)
            pending2 = float(debt2['amount']) - float(debt2['settled_amount'] or 0.0)
            if pending1 <= eps or pending2 <= eps:
                redirect_with('error', 'Alguna de las deudas ya está saldada.', return_rate, return_second_order)
                return

            if not (
                debt1['from_participant_id'] == debt2['to_participant_id'] and
                debt1['to_participant_id'] == debt2['from_participant_id']
            ):
                redirect_with('error', 'Las deudas no pertenecen al mismo par de personas.', return_rate, return_second_order)
                return

            currency1 = debt1['currency']
            currency2 = debt2['currency']

            apply1 = apply2 = 0.0
            if currency1 == currency2:
                min_pending = min(pending1, pending2)
                apply1 = pending1 if pending1 <= pending2 else min_pending
                apply2 = pending2 if pending2 <= pending1 else min_pending
            else:
                if exchange_rate_value is None:
                    redirect_with('error', 'Se requiere tipo de cambio para cancelar monedas distintas.', return_rate, return_second_order)
                    return
                if {currency1, currency2} != {'USD', 'ARS'}:
                    redirect_with('error', 'Solo se admiten cancelaciones entre USD y ARS.', return_rate, return_second_order)
                    return
                amount1_base = pending1 * exchange_rate_value if currency1 == 'USD' else pending1
                amount2_base = pending2 * exchange_rate_value if currency2 == 'USD' else pending2
                min_base = min(amount1_base, amount2_base)
                if min_base <= eps:
                    redirect_with('error', 'Los montos son demasiado pequeños para cancelar.', return_rate, return_second_order)
                    return
                if amount1_base <= amount2_base:
                    apply1 = pending1
                    converted = min_base if currency2 == 'ARS' else min_base / exchange_rate_value
                    apply2 = min(pending2, converted)
                else:
                    apply2 = pending2
                    converted = min_base if currency1 == 'ARS' else min_base / exchange_rate_value
                    apply1 = min(pending1, converted)

            if apply1 <= eps or apply2 <= eps:
                redirect_with('error', 'No se pudo determinar el monto a cancelar.', return_rate, return_second_order)
                return

            participant_ids = {
                debt1['from_participant_id'], debt1['to_participant_id'],
                debt2['from_participant_id'], debt2['to_participant_id']
            }
            placeholders = ','.join('?' for _ in participant_ids)
            if participant_ids:
                rows_part = conn.execute(
                    f"SELECT * FROM participants WHERE id IN ({placeholders})",
                    tuple(participant_ids)
                ).fetchall()
                for row in rows_part:
                    participants_map[row['id']] = dict(row)

            today = datetime.date.today().isoformat()
            settlements_to_apply = [
                {'debt': debt1, 'amount': apply1},
                {'debt': debt2, 'amount': apply2}
            ]

            with conn:
                for item in settlements_to_apply:
                    amt = item['amount']
                    if amt <= eps:
                        continue
                    conn.execute(
                        "UPDATE debts SET settled_amount = MIN(amount, settled_amount + ?) WHERE id = ?",
                        (amt, item['debt']['id'])
                    )
                    conn.execute(
                        "INSERT INTO debt_settlements (debt_id, amount, date) VALUES (?, ?, ?)",
                        (item['debt']['id'], amt, today)
                    )

            affected_projects = {debt1['project_id'], debt2['project_id']}
        finally:
            conn.close()

        for project_id in affected_projects:
            self.update_project_status(project_id)

        def participant_label(pid: int) -> str:
            participant = participants_map.get(pid)
            if participant and participant.get('name'):
                return participant['name']
            return f"ID {pid}"

        summary_message = (
            f"{participant_label(debt1['from_participant_id'])} → {participant_label(debt1['to_participant_id'])} "
            f"{format_currency(apply1, currency1)}; "
            f"{participant_label(debt2['from_participant_id'])} → {participant_label(debt2['to_participant_id'])} "
            f"{format_currency(apply2, currency2)}"
        )

        if send_email and EMAIL_ENABLED:
            for item in settlements_to_apply:
                amt = item['amount']
                if amt <= eps:
                    continue
                debt = item['debt']
                from_part = participants_map.get(debt['from_participant_id'])
                to_part = participants_map.get(debt['to_participant_id'])
                if from_part and to_part:
                    send_debt_settlement_email(from_part, to_part, amt, debt['currency'], debt['project_name'])

        redirect_with('success', f"Cancelación aplicada: {summary_message}", return_rate, return_second_order)


    def handle_cancel_equivalence_cancel_loop(self, data: Dict[str, Any]) -> None:
        """Procesa la cancelación de un ciclo de deudas (segundo orden)."""
        import urllib.parse as _u

        def redirect_with(status: str, msg: str, keep_rate: Optional[str], keep_second_order: Optional[str]) -> None:
            query = f"/cancel_equivalences?status={status}"
            if keep_rate:
                query += f"&exchange_rate={_u.quote_plus(keep_rate)}"
            if keep_second_order and keep_second_order.lower() in ('yes', 'true', '1'):
                query += "&second_order=yes"
            if msg:
                query += f"&msg={_u.quote_plus(msg)}"
            self.redirect(query)

        rate_param = (data.get('exchange_rate') or '').strip()
        return_rate = (data.get('return_rate') or '').strip()
        return_second_order = (data.get('return_second_order') or '').strip()
        loop_mode = (data.get('loop_mode') or '').strip()
        loop_ids_raw = (data.get('loop_ids') or '').strip()
        send_email = data.get('send_email') == 'yes'

        if loop_mode not in {'same', 'cross'}:
            redirect_with('error', 'Modo de ciclo inválido.', return_rate, return_second_order)
            return

        if not loop_ids_raw:
            redirect_with('error', 'No se recibieron deudas para cancelar el ciclo.', return_rate, return_second_order)
            return

        try:
            loop_ids = [int(part.strip()) for part in loop_ids_raw.split(',') if part.strip()]
        except Exception:
            redirect_with('error', 'Identificadores de deuda inválidos.', return_rate, return_second_order)
            return

        if len(loop_ids) < 3:
            redirect_with('error', 'Un ciclo debe incluir al menos tres deudas.', return_rate, return_second_order)
            return

        exchange_rate_value: Optional[float] = None
        if rate_param:
            try:
                exchange_rate_value = float(rate_param)
                if exchange_rate_value <= 0:
                    raise ValueError
            except Exception:
                redirect_with('error', 'Tipo de cambio inválido.', return_rate, return_second_order)
                return

        if loop_mode == 'cross' and not exchange_rate_value:
            redirect_with('error', 'Se requiere tipo de cambio para cancelar ciclos entre monedas distintas.', return_rate, return_second_order)
            return

        eps = 1e-9
        debts: List[Dict[str, Any]] = []
        apply_amounts: List[float] = []
        affected_projects: set[int] = set()
        conn = get_db_connection()
        participants_map: Dict[int, Dict[str, Any]] = {}
        try:
            placeholders = ','.join('?' for _ in loop_ids)
            rows = conn.execute(
                "SELECT d.*, pr.currency, pr.name AS project_name "
                "FROM debts d JOIN projects pr ON d.project_id = pr.id "
                f"WHERE d.id IN ({placeholders})",
                tuple(loop_ids)
            ).fetchall()

            if len(rows) != len(loop_ids):
                redirect_with('error', 'No se pudieron cargar todas las deudas del ciclo.', return_rate, return_second_order)
                return

            row_map = {row['id']: dict(row) for row in rows}
            for debt_id in loop_ids:
                debt = row_map.get(debt_id)
                if not debt:
                    redirect_with('error', 'Una de las deudas del ciclo no existe.', return_rate, return_second_order)
                    return
                pending = float(debt['amount']) - float(debt['settled_amount'] or 0.0)
                if pending <= eps:
                    redirect_with('error', 'Alguna de las deudas del ciclo ya está saldada.', return_rate, return_second_order)
                    return
                debt['pending'] = pending
                debts.append(debt)

            for idx, debt in enumerate(debts):
                next_debt = debts[(idx + 1) % len(debts)]
                if debt['to_participant_id'] != next_debt['from_participant_id']:
                    redirect_with('error', 'Las deudas no forman un ciclo válido.', return_rate, return_second_order)
                    return

            currencies = {debt['currency'] for debt in debts}
            if loop_mode == 'same':
                if len(currencies) != 1:
                    redirect_with('error', 'El ciclo debe ser de una única moneda.', return_rate, return_second_order)
                    return
                min_pending = min(debt['pending'] for debt in debts)
                if min_pending <= eps:
                    redirect_with('error', 'Los montos del ciclo son demasiado pequeños para cancelar.', return_rate, return_second_order)
                    return
                apply_amounts = [min_pending for _ in debts]
            else:  # cross
                if not currencies.issubset({'USD', 'ARS'}):
                    redirect_with('error', 'Solo se admiten ciclos entre USD y ARS.', return_rate, return_second_order)
                    return
                assert exchange_rate_value is not None
                rate = exchange_rate_value
                base_amounts = []
                for debt in debts:
                    if debt['currency'] == 'USD':
                        base_amounts.append(debt['pending'] * rate)
                    else:
                        base_amounts.append(debt['pending'])
                min_base = min(base_amounts)
                if min_base <= eps:
                    redirect_with('error', 'Los montos convertidos del ciclo son demasiado pequeños.', return_rate, return_second_order)
                    return
                for debt in debts:
                    if debt['currency'] == 'USD':
                        apply = min(debt['pending'], min_base / rate)
                    else:
                        apply = min(debt['pending'], min_base)
                    if apply <= eps:
                        redirect_with('error', 'No se pudo determinar un monto válido para alguna deuda.', return_rate, return_second_order)
                        return
                    apply_amounts.append(apply)

            participant_ids = set()
            for debt in debts:
                participant_ids.add(debt['from_participant_id'])
                participant_ids.add(debt['to_participant_id'])
            if participant_ids:
                part_placeholders = ','.join('?' for _ in participant_ids)
                rows_part = conn.execute(
                    f"SELECT * FROM participants WHERE id IN ({part_placeholders})",
                    tuple(participant_ids)
                ).fetchall()
                for row in rows_part:
                    participants_map[row['id']] = dict(row)

            today = datetime.date.today().isoformat()
            with conn:
                for debt, apply_amount in zip(debts, apply_amounts):
                    if apply_amount <= eps:
                        continue
                    conn.execute(
                        "UPDATE debts SET settled_amount = MIN(amount, settled_amount + ?) WHERE id = ?",
                        (apply_amount, debt['id'])
                    )
                    conn.execute(
                        "INSERT INTO debt_settlements (debt_id, amount, date) VALUES (?, ?, ?)",
                        (debt['id'], apply_amount, today)
                    )

            affected_projects = {debt['project_id'] for debt in debts}
        finally:
            conn.close()

        for project_id in affected_projects:
            self.update_project_status(project_id)

        def participant_label(pid: int) -> str:
            participant = participants_map.get(pid)
            if participant and participant.get('name'):
                return participant['name']
            return f"ID {pid}"

        summary_parts: List[str] = []
        for debt, apply_amount in zip(debts, apply_amounts):
            summary_parts.append(
                f"{participant_label(debt['from_participant_id'])} → {participant_label(debt['to_participant_id'])} "
                f"{format_currency(apply_amount, debt['currency'])}"
            )
        summary_message = '; '.join(summary_parts)

        if send_email and EMAIL_ENABLED:
            for debt, apply_amount in zip(debts, apply_amounts):
                if apply_amount <= eps:
                    continue
                from_part = participants_map.get(debt['from_participant_id'])
                to_part = participants_map.get(debt['to_participant_id'])
                if from_part and to_part:
                    send_debt_settlement_email(from_part, to_part, apply_amount, debt['currency'], debt['project_name'])

        redirect_with('success', f"Cancelación de ciclo aplicada: {summary_message}", return_rate, return_second_order)


    def handle_group_view(self, group_id: int) -> None:
        """Muestra el detalle de un grupo con la tabla de sus proyectos."""
        conn = get_db_connection()
        grp = conn.execute("SELECT id, name FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not grp:
            conn.close()
            self.send_error(404, 'Grupo no encontrado')
            return

        projects = conn.execute(
            "SELECT id, name, total_amount, currency, is_open, status FROM projects WHERE group_id = ? ORDER BY id",
            (group_id,)
        ).fetchall()
        conn.close()

        write_access = self.has_write_access()
        body_parts = []
        body_parts.append(f"<h1>Grupo: {html.escape(grp['name'])}</h1>")
        if not projects:
            body_parts.append('<p>Este grupo no tiene proyectos.</p>')
        else:
            body_parts.append('<table><tr><th>ID</th><th>Nombre</th><th>Monto total</th><th>Moneda</th><th>Estado</th><th>Acciones</th></tr>')
            for proj in projects:
                status = proj.get('status', 'open_collecting')
                if status == 'open_collecting':
                    state = 'Abierto - Faltan pagos'
                    row_class = 'status-yellow'
                elif status == 'open_ready':
                    state = 'Abierto - Listo para saldar'
                    row_class = 'status-blue'
                elif status == 'closed_settle':
                    state = 'Cerrado - Listo para saldar'
                    row_class = 'status-blue'
                elif status == 'finished':
                    state = 'Finalizado'
                    row_class = 'status-green'
                else:
                    state = html.escape(str(status))
                    row_class = ''

                actions = [
                    f"<a class='button' href='/project?id={proj['id']}'>Ver</a>",
                ]
                if write_access:
                    actions.append(f"<a class='button' href='/project/edit?id={proj['id']}'>Editar</a>")
                    if status in ('open_collecting', 'open_ready'):
                        actions.append(
                            f"<a class='button' href='/project/close?id={proj['id']}' onclick=\"return confirm('¿Cerrar el proyecto? No podrás agregar nuevos pagos o gastos, pero sí saldar deudas pendientes.');\">Cerrar</a>"
                        )
                    elif status in ('closed_settle',):
                        actions.append(f"<a class='button' href='/project/open?id={proj['id']}'>Abrir</a>")
                    actions.append(
                        f"<a class='button' href='/project/delete?id={proj['id']}' onclick=\"return confirm('¿Eliminar proyecto? Esta acción no se puede deshacer.');\">Eliminar</a>"
                    )
                else:
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Editar</span>")
                    if status in ('open_collecting', 'open_ready'):
                        actions.append("<span class='button disabled' title='Disponible solo para administradores'>Cerrar</span>")
                    elif status in ('closed_settle',):
                        actions.append("<span class='button disabled' title='Disponible solo para administradores'>Abrir</span>")
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Eliminar</span>")

                body_parts.append(
                    f"<tr class='{row_class}'>"
                    f"<td>{proj['id']}</td>"
                    f"<td>{html.escape(proj['name'])}</td>"
                    f"<td>{format_currency(proj['total_amount'], proj['currency'])}</td>"
                    f"<td>{html.escape(proj['currency'])}</td>"
                    f"<td>{state}</td>"
                    f"<td>{' '.join(actions)}</td></tr>"
                )
            body_parts.append('</table>')

        body_parts.append('<p><a class="button" href="/">Volver al índice</a></p>')
        self.respond(f"Grupo {grp['name']}", '\n'.join(body_parts))

    def handle_group_edit_form(self, group_id: int, error_message: Optional[str] = None) -> None:
        """Formulario para editar el nombre de un grupo."""
        conn = get_db_connection()
        grp = conn.execute("SELECT id, name FROM groups WHERE id = ?", (group_id,)).fetchone()
        conn.close()
        
        if not grp:
            self.send_error(404, 'Grupo no encontrado')
            return
        
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ''
        
        body = f"""
        <h1>Editar grupo</h1>
        {error_html}
        <form method="post" action="/group/edit">
            <input type="hidden" name="id" value="{group_id}">
            <label for="name">Nombre del grupo:</label><br>
            <input type="text" id="name" name="name" value="{html.escape(grp['name'])}" required><br>
            <input type="submit" value="Guardar cambios">
        </form>
        <p><a class="button" href="/">Volver al índice</a></p>
        """
        self.respond('Editar grupo', body)

    def handle_group_edit_post(self, data: Dict[str, Any]) -> None:
        """Procesar la edición del nombre de un grupo."""
        try:
            group_id = int(data.get('id'))
        except Exception:
            self.send_error(400, 'ID de grupo inválido')
            return
        
        name = (data.get('name') or '').strip()
        if not name:
            self.handle_group_edit_form(group_id, 'El nombre del grupo es obligatorio')
            return
        
        conn = get_db_connection()
        
        # Verificar que el grupo existe
        grp = conn.execute("SELECT id FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not grp:
            conn.close()
            self.send_error(404, 'Grupo no encontrado')
            return
        
        # Verificar que no existe otro grupo con ese nombre
        existing = conn.execute("SELECT id FROM groups WHERE name = ? AND id != ?", (name, group_id)).fetchone()
        if existing:
            conn.close()
            self.handle_group_edit_form(group_id, 'Ya existe otro grupo con ese nombre')
            return
        
        # Actualizar el nombre
        with conn:
            conn.execute("UPDATE groups SET name = ? WHERE id = ?", (name, group_id))
        conn.close()
        
        self.redirect('/')

    def handle_group_delete(self, group_id: int) -> None:
        """Eliminar un grupo (los proyectos quedan sin grupo, no se eliminan)."""
        conn = get_db_connection()
        
        # Verificar que el grupo existe
        grp = conn.execute("SELECT id FROM groups WHERE id = ?", (group_id,)).fetchone()
        if not grp:
            conn.close()
            self.send_error(404, 'Grupo no encontrado')
            return
        
        with conn:
            # Primero, quitar el group_id de todos los proyectos de este grupo
            conn.execute("UPDATE projects SET group_id = NULL WHERE group_id = ?", (group_id,))
            
            # Luego, eliminar el grupo
            conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
        
        conn.close()
        self.redirect('/')

    def handle_add_resource_form(self, project_id: int, error_message: Optional[str] = None) -> None:
        """Formulario para agregar un recurso (hipervínculo) al proyecto."""
        conn = get_db_connection()
        pr = conn.execute("SELECT id, name FROM projects WHERE id = ?", (project_id,)).fetchone()
        conn.close()
        if not pr:
            self.send_error(404, 'Proyecto no encontrado')
            return
        
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ''
        body = f"""
        <h1>Agregar recurso al proyecto</h1>
        <p><strong>Proyecto:</strong> {html.escape(pr['name'])}</p>
        {error_html}
        <form method="post" action="/project/add_resource">
            <input type="hidden" name="project_id" value="{project_id}">
            <label for="url">URL:</label><br>
            <input type="text" id="url" name="url" required placeholder="https://ejemplo.com"><br>
            <label for="link_text">Texto del enlace:</label><br>
            <input type="text" id="link_text" name="link_text" required placeholder="Descripción del recurso"><br>
            <input type="submit" value="Agregar recurso">
        </form>
        <p><a class="button" href="/project?id={project_id}">Volver al proyecto</a></p>
        """
        self.respond('Agregar recurso', body)

    def handle_add_resource_post(self, data: Dict[str, Any]) -> None:
        """Procesar la creación de un nuevo recurso."""
        try:
            project_id = int(data.get('project_id'))
        except Exception:
            self.send_error(400, 'ID de proyecto inválido')
            return
        
        url = (data.get('url') or '').strip()
        link_text = (data.get('link_text') or '').strip()
        
        if not url or not link_text:
            self.handle_add_resource_form(project_id, 'URL y texto del enlace son obligatorios')
            return
        
        conn = get_db_connection()
        # Verificar que el proyecto existe
        pr = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return
        
        with conn:
            conn.execute(
                "INSERT INTO project_resources (project_id, url, link_text) VALUES (?, ?, ?)",
                (project_id, url, link_text)
            )
        conn.close()
        self.redirect(f'/project?id={project_id}')

    def handle_delete_resource(self, resource_id: int) -> None:
        """Eliminar un recurso del proyecto."""
        conn = get_db_connection()
        resource = conn.execute(
            "SELECT project_id FROM project_resources WHERE id = ?",
            (resource_id,)
        ).fetchone()
        if not resource:
            conn.close()
            self.send_error(404, 'Recurso no encontrado')
            return
        
        project_id = resource['project_id']
        with conn:
            conn.execute("DELETE FROM project_resources WHERE id = ?", (resource_id,))
        conn.close()
        self.redirect(f'/project?id={project_id}')

    def handle_personal_debts(self, project_id: int) -> None:
        """Sección de DEUDAS PERSONALES (no asociadas a pagos). Se pueden crear y saldar libremente.
        Al saldar: resta del 'recibido' del deudor y suma al 'recibido' del acreedor (puede quedar negativo)."""
        
        # Capturar mensajes de email desde querystring
        email_success_msg = None
        email_error_msg = None
        try:
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query or "")
            if 'email_sent' in qs:
                if qs['email_sent'][0] == 'yes' and 'email_msg' in qs:
                    email_success_msg = qs['email_msg'][-1]
                elif qs['email_sent'][0] == 'no' and 'email_msg' in qs:
                    email_error_msg = qs['email_msg'][-1]
        except Exception:
            pass
        
        conn = get_db_connection()
        pr = conn.execute("SELECT id, name, currency FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return

        # Participantes activos del proyecto (para selector)
        parts = conn.execute(
            "SELECT pp.participant_id AS id, p.name FROM project_participants pp "
            "JOIN participants p ON p.id = pp.participant_id "
            "WHERE pp.project_id = ? AND pp.removed = 0 ORDER BY p.name",
            (project_id,)
        ).fetchall()

        # Deudas personales de este proyecto
        debts = conn.execute(
            "SELECT d.id, d.from_participant_id AS from_id, d.to_participant_id AS to_id, "
            "       d.amount, d.settled_amount, "
            "       p1.name AS from_name, p2.name AS to_name "
            "FROM debts d "
            "JOIN participants p1 ON p1.id = d.from_participant_id "
            "JOIN participants p2 ON p2.id = d.to_participant_id "
            "WHERE d.project_id = ? AND d.type = 'personal' "
            "ORDER BY d.id",
            (project_id,)
        ).fetchall()
        conn.close()

        options = ''.join(
            f"<option value='{r['id']}'>{html.escape(r['name'])}</option>"
            for r in parts
        )

        write_access = self.has_write_access()
        body = []
        if email_success_msg:
            body.append(f"<p class='success'>✓ Email enviado: {html.escape(email_success_msg)}</p>")
        if email_error_msg:
            body.append(f"<p class='error'>⚠ Error al enviar email: {html.escape(email_error_msg)}</p>")
        body.append(f"<h1>Deudas personales — {html.escape(pr['name'])}</h1>")
        body.append("<p>Las deudas personales NO afectan la estructura del proyecto ni dependen de pagos. "
                    "Al saldar, el monto recibido del deudor disminuye y el del acreedor aumenta.</p>")
        # Crear nueva
        body.append("<h2>Crear nueva deuda personal</h2>")
        if write_access:
            body.append(f"""
                <form method="post" action="/personal_debt/create">
                    <input type="hidden" name="project_id" value="{project_id}">
                    <table>
                    <tr><th>De</th><td><select name="from_id" required>{options}</select></td></tr>
                    <tr><th>A</th><td><select name="to_id" required>{options}</select></td></tr>
                    <tr><th>Monto</th><td><input type="number" step="0.01" name="amount" required></td></tr>
                    </table>
                    <input type="submit" value="Crear deuda personal">
                </form>
            """)
        else:
            body.append("<p><span class='button disabled' title='Disponible solo para administradores'>Crear deuda personal</span></p>")

        # Listado
        body.append("<h2>Listado</h2>")
        if not debts:
            body.append("<p>No hay deudas personales.</p>")
        else:
            body.append('<table><tr><th>ID</th><th>De</th><th>A</th><th>Monto</th><th>Saldado</th><th>Pendiente</th><th>Acción</th></tr>')
            for d in debts:
                pending = d['amount'] - d['settled_amount']
                actions: List[str] = []
                if pending > 1e-9:
                    if write_access:
                        email_checkbox = ""
                        if EMAIL_ENABLED:
                            email_checkbox = " <label style='font-size:12px; margin-left: 8px; font-weight: normal;'><input type='checkbox' name='send_email' value='yes'> Notificar</label>"
                        actions.append(
                            f"<form method='post' action='/debt/settle' style='margin:0;'>"
                            f"<input type='hidden' name='debt_id' value='{d['id']}'>"
                            f"<input type='number' step='0.01' name='amount' min='0' max='{pending:.2f}' value='{pending:.2f}' required>"
                            " <input type='submit' value='Saldar'>"
                            f"{email_checkbox}"
                            "</form>"
                        )
                    else:
                        actions.append("<span class='button disabled' title='Disponible solo para administradores'>Saldar</span>")
                else:
                    actions.append("<span class='success'>Saldado</span>")

                if write_access:
                    if d['settled_amount'] <= 1e-9:
                        actions.append(
                            f"<a class='button' href='/debt/delete?id={d['id']}' onclick=\"return confirm('¿Eliminar deuda personal?');\">Eliminar</a>"
                        )
                    else:
                        actions.append("<span class='button disabled' title='No se puede eliminar porque tiene saldos registrados'>Eliminar</span>")
                else:
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Eliminar</span>")

                action_cell = ' '.join(actions) if actions else '-'
                body.append(
                    f"<tr><td>{d['id']}</td>"
                    f"<td>{html.escape(d['from_name'])}</td>"
                    f"<td>{html.escape(d['to_name'])}</td>"
                    f"<td>{format_currency(d['amount'], pr['currency'])}</td>"
                    f"<td>{format_currency(d['settled_amount'], pr['currency'])}</td>"
                    f"<td>{format_currency(pending, pr['currency'])}</td>"
                    f"<td>{action_cell}</td></tr>"
                )
            body.append('</table>')

        body.append(f"<p><a class='button' href='/project?id={project_id}'>Volver al proyecto</a></p>")
        self.respond('Deudas personales', '\n'.join(body))

    def handle_personal_debt_create_post(self, data: Dict[str, Any]) -> None:
        """Crear una deuda de tipo 'personal' (payment_id = NULL)."""
        try:
            project_id = int(data.get('project_id'))
            from_id = int(data.get('from_id'))
            to_id = int(data.get('to_id'))
            amount = float(data.get('amount') or 0.0)
        except Exception:
            self.send_error(400, 'Parámetros inválidos')
            return
        if amount <= 0 or from_id == to_id:
            self.send_error(400, 'Datos inválidos')
            return

        conn = get_db_connection()
        # Validar que ambos estén activos en el proyecto (removed=0)
        ok_from = conn.execute(
            "SELECT 1 FROM project_participants WHERE project_id = ? AND participant_id = ? AND removed = 0",
            (project_id, from_id)
        ).fetchone()
        ok_to = conn.execute(
            "SELECT 1 FROM project_participants WHERE project_id = ? AND participant_id = ? AND removed = 0",
            (project_id, to_id)
        ).fetchone()
        if not ok_from or not ok_to:
            conn.close()
            self.handle_personal_debts(project_id)
            return

        with conn:
            conn.execute(
                "INSERT INTO debts (project_id, payment_id, from_participant_id, to_participant_id, amount, type, settled_amount, expense_id) "
                "VALUES (?, NULL, ?, ?, ?, 'personal', 0.0, NULL)",
                (project_id, from_id, to_id, amount)
            )
        conn.close()
        # No afecta estado del proyecto (status ignora 'personal'), pero por si acaso:
        self.update_project_status(project_id)
        self.redirect(f"/project/personal_debts?project_id={project_id}")



    def handle_project_new(self, params: Dict[str, List[str]]) -> None:
        """Render the form to create a new project (with optional group selection/creation)."""
        # Traer grupos existentes
        conn = get_db_connection()
        groups = conn.execute("SELECT id, name FROM groups ORDER BY name").fetchall()
        conn.close()
        group_options = "<option value=''>-- Ninguno --</option>" + "".join(
            f"<option value='{g['id']}'>{html.escape(g['name'])}</option>" for g in groups
        )
        body = f"""
        <h1>Crear nuevo proyecto</h1>
        <form method="post" action="/projects/new">
            <label for="name">Nombre del proyecto:</label><br>
            <input type="text" id="name" name="name" required><br>

            <label for="total_amount">Monto total (ingreso total):</label><br>
            <input type="number" step="0.01" id="total_amount" name="total_amount" required><br>

            <label for="currency">Moneda:</label><br>
            <select id="currency" name="currency" required>
                <option value="USD">USD</option>
                <option value="ARS">ARS</option>
            </select><br>

            <fieldset>
                <legend>Grupo (opcional)</legend>
                <label for="group_id">Elegir grupo existente:</label><br>
                <select id="group_id" name="group_id">
                    {group_options}
                </select><br>
                <label for="new_group_name">...o crear grupo nuevo:</label><br>
                <input type="text" id="new_group_name" name="new_group_name" placeholder="Nombre del grupo">
            </fieldset><br>

            <input type="submit" value="Crear proyecto">
        </form>
        <p><a class="button" href="/">Volver</a></p>
        """
        self.respond('Nuevo proyecto', body)


    def handle_project_new_post(self, data: Dict[str, Any]) -> None:
        """Process submission of new project creation (with optional group)."""
        name = data.get('name', '').strip()
        total_amount = float(data.get('total_amount', '0') or 0)
        currency = (data.get('currency', '') or '').strip().upper()

        if not name or not currency:
            self.send_error(400, 'Nombre y moneda requeridos')
            return

        # Resolver grupo: group_id explícito o crear uno nuevo
        group_id: Optional[int] = None
        raw_group_id = (data.get('group_id') or '').strip()
        new_group_name = (data.get('new_group_name') or '').strip()

        conn = get_db_connection()
        try:
            with conn:
                if new_group_name:
                    # Crear si no existe (o recuperar si ya existe)
                    row = conn.execute("SELECT id FROM groups WHERE name = ?", (new_group_name,)).fetchone()
                    if row:
                        group_id = row['id']
                    else:
                        curg = conn.execute("INSERT INTO groups (name) VALUES (?)", (new_group_name,))
                        group_id = curg.lastrowid
                elif raw_group_id:
                    try:
                        group_id = int(raw_group_id)
                    except Exception:
                        group_id = None

                cur = conn.execute(
                    "INSERT INTO projects (name, total_amount, currency, group_id) VALUES (?, ?, ?, ?)",
                    (name, total_amount, currency, group_id)
                )
                project_id = cur.lastrowid
        finally:
            conn.close()

        self.redirect(f'/project?id={project_id}')

    def handle_project_edit_form(self, project_id: int, error_message: Optional[str] = None) -> None:
        """Formulario para editar nombre, total, moneda y grupo de un proyecto."""
        conn = get_db_connection()
        pr = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return
        groups = conn.execute("SELECT id, name FROM groups ORDER BY name").fetchall()
        conn.close()

        def sel(val, opt): return "selected" if val == opt else ""
        group_options = "<option value=''>-- Ninguno --</option>" + "".join(
            f"<option value='{g['id']}' {'selected' if pr.get('group_id')==g['id'] else ''}>{html.escape(g['name'])}</option>"
            for g in groups
        )
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ""

        body = f"""
        <h1>Editar proyecto</h1>
        {error_html}
        <form method="post" action="/project/edit">
            <input type="hidden" name="id" value="{project_id}">
            <label for="name">Nombre del proyecto:</label><br>
            <input type="text" id="name" name="name" value="{html.escape(pr['name'])}" required><br>

            <label for="total_amount">Monto total (ingreso total):</label><br>
            <input type="number" step="0.01" id="total_amount" name="total_amount" value="{pr['total_amount']}" required><br>

            <label for="currency">Moneda:</label><br>
            <select id="currency" name="currency" required>
                <option value="USD" {sel(pr['currency'],'USD')}>USD</option>
                <option value="ARS" {sel(pr['currency'],'ARS')}>ARS</option>
            </select><br>

            <fieldset>
                <legend>Grupo (opcional)</legend>
                <label for="group_id">Elegir grupo existente:</label><br>
                <select id="group_id" name="group_id">
                    {group_options}
                </select><br>
                <label for="new_group_name">...o crear grupo nuevo:</label><br>
                <input type="text" id="new_group_name" name="new_group_name" placeholder="Nombre del grupo">
            </fieldset><br>

            <p><em>Nota:</em> no se puede bajar el monto total por debajo de <strong>gastos + montos fijos</strong> ya definidos.</p>

            <input type="submit" value="Guardar cambios">
        </form>
        <p><a class="button" href="/project?id={project_id}">Volver</a></p>
        """
        self.respond('Editar proyecto', body)

    def handle_project_edit_post(self, data: Dict[str, Any]) -> None:
        """Guarda cambios del proyecto con validación de 'no bajar total' por debajo de (gastos + fijos)."""
        try:
            project_id = int(data.get('id'))
        except Exception:
            self.send_error(400, 'ID inválido')
            return

        name = (data.get('name') or '').strip()
        currency = (data.get('currency') or '').strip().upper()
        try:
            new_total = float(data.get('total_amount') or 0.0)
        except Exception:
            new_total = 0.0

        if not name or not currency or new_total <= 0:
            self.handle_project_edit_form(project_id, 'Datos inválidos')
            return

        raw_group_id = (data.get('group_id') or '').strip()
        new_group_name = (data.get('new_group_name') or '').strip()
        group_id: Optional[int] = None

        conn = get_db_connection()
        pr = conn.execute("SELECT id FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return

        # Calcular gastos + fijos con el NUEVO total (porque fijos absolutos % dependen del total)
        rows_fixed = conn.execute(
            "SELECT fixed_type, fixed_value FROM project_participants WHERE project_id = ? AND removed = 0",
            (project_id,)
        ).fetchall()
        fixed_total = 0.0
        for r in rows_fixed:
            if r['fixed_type'] == 'fixed':
                fixed_total += r['fixed_value']
            elif r['fixed_type'] == 'absolute_percentage':
                fixed_total += (r['fixed_value'] * new_total / 100.0)

        expenses_total = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS t FROM expenses WHERE project_id = ?",
            (project_id,)
        ).fetchone()['t']

        if fixed_total + expenses_total > new_total + 1e-6:
            conn.close()
            self.handle_project_edit_form(project_id, 'Con el nuevo total, gastos + fijos superarían el monto del proyecto.')
            return

        # Resolver/crear grupo
        try:
            with conn:
                if new_group_name:
                    row = conn.execute("SELECT id FROM groups WHERE name = ?", (new_group_name,)).fetchone()
                    if row:
                        group_id = row['id']
                    else:
                        curg = conn.execute("INSERT INTO groups (name) VALUES (?)", (new_group_name,))
                        group_id = curg.lastrowid
                elif raw_group_id:
                    try:
                        group_id = int(raw_group_id)
                    except Exception:
                        group_id = None

                conn.execute(
                    "UPDATE projects SET name = ?, total_amount = ?, currency = ?, group_id = ? WHERE id = ?",
                    (name, new_total, currency, group_id, project_id)
                )
        finally:
            conn.close()

        # Recalcular asignaciones (cambian fijos % y pool variable) y estado
        self.recalculate_allocations(project_id)
        self.update_project_status(project_id)
        self.redirect('/')

    def handle_payment_assign_debt_post(self, data: Dict[str, Any]) -> None:
        """
        Crea una deuda manual asociada a un pago, con validaciones de:
        - No exceder el saldo libre del pago.
        - Si es gasto, no exceder el remanente del gasto (asignado en otros pagos).
        - Monto > 0 (si no, NO crea nada y muestra error).
        Espera estos campos en el POST:
        - payment_id (int)
        - target_type: 'participant' | 'expense'
        - target_id:  participant_id si target_type='participant', expense_id si 'expense'
        - mode: 'abs' | 'pct'  (valor absoluto o % del MONTO DEL PAGO)
        - value: float
        """
        # --- Parseo básico ---
        try:
            payment_id = int(data.get('payment_id'))
            target_type = (data.get('target_type') or '').strip()
            target_id = int(data.get('target_id'))
            mode = (data.get('mode') or 'abs').strip()
            value_raw = data.get('value', '')
            value = float(value_raw) if value_raw not in (None, '') else 0.0
        except Exception:
            self.send_error(400, 'Parámetros inválidos')
            return

        if target_type not in ('participant', 'expense') or mode not in ('abs', 'pct'):
            self.send_error(400, 'Parámetros inválidos')
            return

        conn = get_db_connection()
        pay = conn.execute(
            "SELECT p.id, p.project_id, p.amount, p.receiver_id, pr.currency "
            "FROM payments p JOIN projects pr ON pr.id = p.project_id "
            "WHERE p.id = ?",
            (payment_id,)
        ).fetchone()
        if not pay:
            conn.close()
            self.send_error(404, 'Pago no encontrado')
            return

        project_id = pay['project_id']
        currency = pay['currency']
        payer_id = pay['receiver_id']
        pay_amount = float(pay['amount'])

        # Asignado (en este pago) hasta ahora: suma de TODAS las deudas del pago (comp + expense), sin importar saldadas.
        row = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS a FROM debts WHERE payment_id = ?",
            (payment_id,)
        ).fetchone()
        assigned_in_payment = float(row['a'] or 0.0)
        payment_free = pay_amount - assigned_in_payment  # saldo libre del pago para nuevas deudas

        # Monto solicitado (según modo)
        desired = 0.0
        if mode == 'abs':
            desired = float(value)
        else:  # 'pct' -> porcentaje del MONTO DEL PAGO (no del remanente)
            desired = pay_amount * (float(value) / 100.0)

        # Redondeo “sano” pero verificamos > 0 antes de insertar
        EPS = 1e-9
        if desired <= EPS:
            conn.close()
            # Volvemos a la pantalla del pago con el error
            self.handle_payment_debts(payment_id, error_message=f'El monto resultante es 0. No se creó deuda.')
            return

        # Validaciones específicas y armado de INSERT
        if target_type == 'expense':
            # Debe existir el gasto y saber quién lo hizo (to_participant_id = spender)
            exp = conn.execute(
                "SELECT e.id, e.project_id, e.amount, e.participant_id AS spender_id "
                "FROM expenses e WHERE e.id = ? AND e.project_id = ?",
                (target_id, project_id)
            ).fetchone()
            if not exp:
                conn.close()
                self.send_error(404, 'Gasto no encontrado')
                return

            # Remanente del gasto (independiente de si está saldado o no): total del gasto - ya ASIGNADO en todas las deudas (de tipo expense)
            row = conn.execute(
                "SELECT COALESCE(SUM(amount),0.0) AS a FROM debts WHERE project_id = ? AND type = 'expense' AND expense_id = ?",
                (project_id, exp['id'])
            ).fetchone()
            already_assigned_to_expense = float(row['a'] or 0.0)
            remaining_expense = max(exp['amount'] - already_assigned_to_expense, 0.0)

            if remaining_expense <= EPS:
                conn.close()
                self.handle_payment_debts(payment_id, error_message='Este gasto ya está totalmente asignado en otros pagos.')
                return

            # Máximo que se puede asignar ahora: lo que queda del gasto y lo que queda del pago
            max_allowed = min(remaining_expense, max(payment_free, 0.0))
            if desired > max_allowed + EPS:
                conn.close()
                self.handle_payment_debts(
                    payment_id,
                    error_message=f'No se puede asignar {format_currency(desired, currency)}. '
                                f'Máximo disponible para este gasto con este pago: {format_currency(max_allowed, currency)}.'
                )
                return

            # OK, crear deuda de gasto
            with conn:
                conn.execute(
                    "INSERT INTO debts (project_id, payment_id, from_participant_id, to_participant_id, amount, type, settled_amount, expense_id) "
                    "VALUES (?, ?, ?, ?, ?, 'expense', 0.0, ?)",
                    (project_id, payment_id, payer_id, exp['spender_id'], desired, exp['id'])
                )
            conn.close()
            self.redirect(f"/payment/debts?payment_id={payment_id}")
            return

        else:
            # target_type == 'participant'  -> deuda de compensación manual (type='comp')
            # (Permitimos autodeuda: from=receiver_id, to=target_id)
            to_participant_id = target_id

            # Para personas solo validamos contra el saldo del pago (no imponemos tope por "proyectado")
            max_allowed = max(payment_free, 0.0)
            if max_allowed <= EPS:
                conn.close()
                self.handle_payment_debts(payment_id, error_message='Este pago ya no tiene saldo libre para asignar.')
                return

            if desired > max_allowed + EPS:
                conn.close()
                self.handle_payment_debts(
                    payment_id,
                    error_message=f'No se puede asignar {format_currency(desired, currency)}. '
                                f'Máximo disponible en este pago: {format_currency(max_allowed, currency)}.'
                )
                return

            # OK, crear deuda de compensación
            with conn:
                conn.execute(
                    "INSERT INTO debts (project_id, payment_id, from_participant_id, to_participant_id, amount, type, settled_amount, expense_id) "
                    "VALUES (?, ?, ?, ?, ?, 'comp', 0.0, NULL)",
                    (project_id, payment_id, payer_id, to_participant_id, desired)
                )
            conn.close()
            self.redirect(f"/payment/debts?payment_id={payment_id}")
    

    def handle_project_view(self, project_id: int, error_message: Optional[str] = None) -> None:
        """Vista del proyecto en modo MANUAL: 
        - Proyectado = fijo + variable según reglas del proyecto
        - Asignado = suma de deudas (saldadas o no)
        - Recibido = suma de settlements
        - Adeudado = Asignado - Recibido
        """
        conn = get_db_connection()
        project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not project:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return

        # Participantes activos
        participants = conn.execute(
            "SELECT pp.id AS pp_id, pp.participant_id, p.name, pp.fixed_type, pp.fixed_value, pp.variable_type, pp.variable_value, pp.removed "
            "FROM project_participants pp JOIN participants p ON pp.participant_id = p.id "
            "WHERE pp.project_id = ? AND pp.removed = 0 ORDER BY pp.id",
            (project_id,)
        ).fetchall()

        # Gastos
        expenses = conn.execute(
            "SELECT e.id, e.description, e.amount, e.date, e.participant_id AS spender_id, p.name AS spender_name "
            "FROM expenses e JOIN participants p ON e.participant_id = p.id WHERE e.project_id = ? ORDER BY e.id",
            (project_id,)
        ).fetchall()

        # Pagos
        payments = conn.execute(
            "SELECT pay.id, pay.amount, pay.date, pay.receiver_id, rec.name AS receiver_name, pay.invoice_cost "
            "FROM payments pay JOIN participants rec ON pay.receiver_id = rec.id WHERE pay.project_id = ? ORDER BY pay.id",
            (project_id,)
        ).fetchall()

        # Totales para proyectado variable
        total_expenses = sum(e['amount'] for e in expenses)
        total_fixed_all = 0.0
        for pp in participants:
            if pp['fixed_type']=='fixed':
                total_fixed_all += pp['fixed_value']
            elif pp['fixed_type']=='absolute_percentage':
                total_fixed_all += project['total_amount']*(pp['fixed_value']/100.0)
        variable_pool = max(project['total_amount'] - total_fixed_all - total_expenses, 0.0)

        var_total = 0.0
        num_eq = 0
        for pp in participants:
            if pp['variable_type']=='variable_percentage':
                var_total += (pp['variable_value']/100.0)*variable_pool
            elif pp['variable_type']=='equitable_share':
                num_eq += 1
        equitable_each = max(variable_pool - var_total, 0.0)/num_eq if num_eq>0 else 0.0

        # Mapas asignado/recibido por participante (compensación)
        assigned_part = {}
        received_part = {}
        for row in conn.execute(
            "SELECT to_participant_id AS pid, COALESCE(SUM(amount),0.0) AS a "
            "FROM debts WHERE project_id = ? AND type IN ('comp','fixed','variable','equitable') "
            "GROUP BY to_participant_id",
            (project_id,)
        ):
            assigned_part[row['pid']] = row['a'] or 0.0
        for row in conn.execute(
            "SELECT d.to_participant_id AS pid, COALESCE(SUM(ds.amount),0.0) AS r "
            "FROM debt_settlements ds JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.project_id = ? AND d.type IN ('comp','fixed','variable','equitable') "
            "GROUP BY d.to_participant_id",
            (project_id,)
        ):
            received_part[row['pid']] = row['r'] or 0.0

        # Ajuste por deudas personales: suman al acreedor (to_id) y restan al deudor (from_id)
        # Guardamos el recibido base (solo del proyecto, sin personales)
        received_part_base = dict(received_part)

        # Delta por deudas personales: suma al acreedor y resta al deudor
        personal_delta = {}
        for row in conn.execute(
            "SELECT d.to_participant_id AS to_id, d.from_participant_id AS from_id, COALESCE(SUM(ds.amount),0.0) AS amt "
            "FROM debt_settlements ds "
            "JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.project_id = ? AND d.type = 'personal' "
            "GROUP BY d.to_participant_id, d.from_participant_id",
            (project_id,)
        ):
            personal_delta[row['to_id']] = personal_delta.get(row['to_id'], 0.0) + (row['amt'] or 0.0)
            personal_delta[row['from_id']] = personal_delta.get(row['from_id'], 0.0) - (row['amt'] or 0.0)


        # Mapas asignado/recibido por gasto
        assigned_exp = {}
        received_exp = {}
        for row in conn.execute(
            "SELECT expense_id AS eid, COALESCE(SUM(amount),0.0) AS a "
            "FROM debts WHERE project_id = ? AND type = 'expense' AND expense_id IS NOT NULL GROUP BY expense_id",
            (project_id,)
        ):
            assigned_exp[row['eid']] = row['a'] or 0.0
        for row in conn.execute(
            "SELECT d.expense_id AS eid, COALESCE(SUM(ds.amount),0.0) AS r "
            "FROM debt_settlements ds JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.project_id = ? AND d.type = 'expense' AND d.expense_id IS NOT NULL GROUP BY d.expense_id",
            (project_id,)
        ):
            received_exp[row['eid']] = row['r'] or 0.0

        # Totales del proyecto
        total_paid = conn.execute("SELECT COALESCE(SUM(amount),0.0) AS t FROM payments WHERE project_id = ?", (project_id,)).fetchone()['t'] or 0.0
        outstanding_debts = conn.execute(
            "SELECT COUNT(*) AS cnt FROM debts WHERE project_id = ? AND amount > settled_amount AND type != 'personal'",
            (project_id,)
        ).fetchone()['cnt']
        conn.close()

        # Estado
        self.update_project_status(project_id)
        project = get_db_connection().execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        status = project.get('status', 'open_collecting')
        write_access = self.has_write_access()

        # HTML
        body_parts: List[str] = []
        if error_message:
            body_parts.append(f"<p class='error'>{html.escape(error_message)}</p>")

        body_parts.append(f"<h1>Proyecto: {html.escape(project['name'])}</h1>")
        body_parts.append(f"<p><strong>Monto total:</strong> {format_currency(project['total_amount'], project['currency'])}</p>")
        body_parts.append(f"<p><strong>Monto recibido:</strong> {format_currency(total_paid, project['currency'])}</p>")
        body_parts.append(f"<p><strong>Gastos totales:</strong> {format_currency(total_expenses, project['currency'])}</p>")
        body_parts.append(f"<p><strong>Pool variable:</strong> {format_currency(variable_pool, project['currency'])}</p>")
        if status == 'open_collecting':
            if write_access:
                action = f"<a class='button' href='/project/close?id={project_id}'>Cerrar proyecto</a>"
            else:
                action = "<span class='button disabled' title='Disponible solo para administradores'>Cerrar proyecto</span>"
            body_parts.append(f"<p>Estado: Abierto - Faltan pagos ({action})</p>")
        elif status == 'open_ready':
            if write_access:
                action = f"<a class='button' href='/project/close?id={project_id}'>Cerrar proyecto</a>"
            else:
                action = "<span class='button disabled' title='Disponible solo para administradores'>Cerrar proyecto</span>"
            body_parts.append(f"<p>Estado: Abierto - Listo para saldar ({action})</p>")
        elif status == 'closed_settle':
            if write_access:
                action = f"<a class='button' href='/project/open?id={project_id}'>Abrir proyecto</a>"
            else:
                action = "<span class='button disabled' title='Disponible solo para administradores'>Abrir proyecto</span>"
            body_parts.append(f"<p>Estado: Cerrado - Listo para saldar ({action})</p>")
        elif status == 'finished':
            if write_access:
                action = f"<a class='button' href='/project/open?id={project_id}'>Reabrir</a>"
            else:
                action = "<span class='button disabled' title='Disponible solo para administradores'>Reabrir</span>"
            body_parts.append(f"<p>Estado: Finalizado {action}</p>")

        # Recursos del proyecto
        conn_resources = get_db_connection()
        resources = conn_resources.execute(
            "SELECT id, url, link_text FROM project_resources WHERE project_id = ? ORDER BY id",
            (project_id,)
        ).fetchall()
        conn_resources.close()

        body_parts.append("<h2>Recursos</h2>")
        if not resources:
            body_parts.append("<p>No hay recursos agregados.</p>")
        else:
            body_parts.append("<table><tr><th>Enlace</th><th>Acciones</th></tr>")
            for res in resources:
                if write_access:
                    resource_action = (
                        f"<a class='button' href='/project/delete_resource?id={res['id']}' onclick=\"return confirm('¿Eliminar este recurso?');\">Eliminar</a>"
                    )
                else:
                    resource_action = "<span class='button disabled' title='Disponible solo para administradores'>Eliminar</span>"
                body_parts.append(
                    f"<tr>"
                    f"<td><a href='{html.escape(res['url'])}' target='_blank' rel='noopener noreferrer'>{html.escape(res['link_text'])}</a></td>"
                    f"<td>{resource_action}</td>"
                    f"</tr>"
                )
            body_parts.append("</table>")
        if write_access:
            body_parts.append(f"<p><a class='button' href='/project/add_resource?project_id={project_id}'>Agregar recurso</a></p>")
            body_parts.append(
                f"<p><a class='button' href='/project/delete?id={project_id}' onclick=\"return confirm('¿Eliminar proyecto? Esta acción no se puede deshacer.');\">Eliminar proyecto</a></p>"
            )
        else:
            body_parts.append(
                "<p><span class='button disabled' title='Disponible solo para administradores'>Agregar recurso</span></p>"
            )
            body_parts.append(
                "<p><span class='button disabled' title='Disponible solo para administradores'>Eliminar proyecto</span></p>"
            )

        # Participantes (Proyectado / Asignado / Recibido / Adeudado)
        body_parts.append("<h2>Participantes</h2>")
        if write_access:
            body_parts.append(
                f"<a class='button' href='/project/add_participant?project_id={project_id}'>Agregar participante</a> "
                f"<a class='button' href='/project/personal_debts?project_id={project_id}'>Deudas personales</a>"
            )
        else:
            body_parts.append(
                "<span class='button disabled' title='Disponible solo para administradores'>Agregar participante</span> "
                f"<a class='button' href='/project/personal_debts?project_id={project_id}'>Deudas personales</a>"
            )
        if not participants:
            body_parts.append("<p>No hay participantes asociados.</p>")
        else:
            body_parts.append('<table><tr>'
                            '<th>ID</th><th>Nombre</th>'
                            '<th>Proyectado</th><th>Asignado</th><th>Recibido</th><th>Adeudado</th>'
                            '<th>Acción</th></tr>')
            for pp in participants:
                # proyectado
                fixed = 0.0
                if pp['fixed_type']=='fixed':
                    fixed = pp['fixed_value']
                elif pp['fixed_type']=='absolute_percentage':
                    fixed = project['total_amount']*(pp['fixed_value']/100.0)
                var = 0.0
                if pp['variable_type']=='variable_percentage':
                    var = (pp['variable_value']/100.0)*variable_pool
                elif pp['variable_type']=='equitable_share':
                    var = equitable_each
                projected = max(fixed+var, 0.0)

                pid = pp['participant_id']
                assigned = assigned_part.get(pid, 0.0)

                # Recibido mostrado = del proyecto + delta personal (se ve el traspaso)
                received_base = received_part_base.get(pid, 0.0)
                received_display = received_base + personal_delta.get(pid, 0.0)

                # Adeudado = asignado - recibido_del_proyecto (NO cuenta personales)
                owed = max(assigned - received_base, 0.0)

                # color
                eps = 1e-6
                if owed <= eps and assigned > eps:
                    row_class = 'status-green'
                elif assigned <= eps and owed > eps:
                    row_class = 'status-yellow'
                elif assigned > eps and owed > eps:
                    row_class = 'status-blue'
                else:
                    row_class = ''

                if write_access:
                    participant_actions = (
                        f"<a class='button' href='/project/edit_participant?pp_id={pp['pp_id']}'>Editar</a> "
                        f"<a class='button' href='/project/remove_participant?project_id={project_id}&pp_id={pp['pp_id']}' onclick=\"return confirm('¿Estás seguro de que quieres desasociar a este participante del proyecto?');\">Desasociar</a>"
                    )
                else:
                    participant_actions = (
                        "<span class='button disabled' title='Disponible solo para administradores'>Editar</span> "
                        "<span class='button disabled' title='Disponible solo para administradores'>Desasociar</span>"
                    )

                body_parts.append(
                    f"<tr class='{row_class}'>"
                    f"<td>{pp['pp_id']}</td>"
                    f"<td>{html.escape(pp['name'])}</td>"
                    f"<td>{format_currency(projected, project['currency'])}</td>"
                    f"<td>{format_currency(assigned, project['currency'])}</td>"
                    f"<td>{format_currency(received_display, project['currency'])}</td>"
                    f"<td>{format_currency(owed, project['currency'])}</td>"
                    f"<td>{participant_actions}</td>"
                    f"</tr>"
                )
            body_parts.append("</table>")

        # Gastos (Proyectado / Asignado / Recibido / Adeudado)
        body_parts.append("<h2>Gastos</h2>")
        if project['is_open']:
            if write_access:
                body_parts.append(f"<a class='button' href='/project/add_expense?project_id={project_id}'>Agregar gasto</a>")
            else:
                body_parts.append("<span class='button disabled' title='Disponible solo para administradores'>Agregar gasto</span>")
        else:
            body_parts.append('<p>No se pueden añadir gastos porque el proyecto está cerrado.</p>')
        if not expenses:
            body_parts.append('<p>No hay gastos.</p>')
        else:
            body_parts.append('<table><tr><th>ID</th><th>Descripción</th><th>Proyectado</th><th>Asignado</th><th>Recibido</th><th>Adeudado</th><th>Fecha</th><th>Hecho por</th><th>Acciones</th></tr>')
            for e in expenses:
                asg = assigned_exp.get(e['id'], 0.0)
                rec = received_exp.get(e['id'], 0.0)
                owed = max(asg - rec, 0.0)

                # color por gasto
                eps = 1e-6
                if rec <= eps:
                    row_class = 'status-yellow'
                elif owed > eps:
                    row_class = 'status-blue'
                else:
                    row_class = 'status-green'

                if write_access:
                    actions = [f"<a class='button' href='/expense/edit?id={e['id']}'>Editar</a>"]
                else:
                    actions = ["<span class='button disabled' title='Disponible solo para administradores'>Editar</span>"]

                body_parts.append(
                    f"<tr class='{row_class}'>"
                    f"<td>{e['id']}</td>"
                    f"<td>{html.escape(e.get('description') or '')}</td>"
                    f"<td>{format_currency(e['amount'], project['currency'])}</td>"
                    f"<td>{format_currency(asg, project['currency'])}</td>"
                    f"<td>{format_currency(rec, project['currency'])}</td>"
                    f"<td>{format_currency(owed, project['currency'])}</td>"
                    f"<td>{html.escape(e['date'])}</td>"
                    f"<td>{html.escape(e['spender_name'])}</td>"
                    f"<td>{' '.join(actions)}</td>"
                    f"</tr>"
                )
            body_parts.append("</table>")

        # Pagos
        body_parts.append("<h2>Pagos recibidos</h2>")
        if project['is_open']:
            if write_access:
                body_parts.append(f"<a class='button' href='/project/add_payment?project_id={project_id}'>Agregar pago</a>")
            else:
                body_parts.append("<span class='button disabled' title='Disponible solo para administradores'>Agregar pago</span>")
        if not payments:
            body_parts.append('<p>No se han registrado pagos.</p>')
        else:
            # mostrar estado según si el pago ya tiene deudas asignadas y/o saldadas
            pay_stats_rows = get_db_connection().execute(
                "SELECT payment_id, COALESCE(SUM(amount),0.0) AS total_debt, COALESCE(SUM(settled_amount),0.0) AS total_settled "
                "FROM debts WHERE project_id = ? GROUP BY payment_id",
                (project_id,)
            ).fetchall()
            pay_stats_map = {r['payment_id']: {'debt': r['total_debt'], 'settled': r['total_settled']} for r in pay_stats_rows}

            body_parts.append('<table><tr><th>ID</th><th>Monto</th><th>Fecha</th><th>Recibido por</th><th>Deudas</th><th>Acciones</th></tr>')
            for pay in payments:
                stats = pay_stats_map.get(pay['id'], {'debt': 0.0, 'settled': 0.0})
                eps = 1e-6
                if stats['debt'] <= eps:
                    pay_class = 'status-yellow'  # ingreso libre aún sin asignar
                    deudas_txt = "Sin deudas"
                elif stats['settled'] + eps < stats['debt']:
                    pay_class = 'status-blue'
                    deudas_txt = f"Asignado: {format_currency(stats['debt'], project['currency'])} · Saldado: {format_currency(stats['settled'], project['currency'])}"
                else:
                    pay_class = 'status-green'
                    deudas_txt = f"Asignado: {format_currency(stats['debt'], project['currency'])} · Saldado: {format_currency(stats['settled'], project['currency'])}"

                actions = [f"<a class='button' href='/payment/debts?payment_id={pay['id']}'>Gestionar</a>"]
                if write_access:
                    actions.append(f"<a class='button' href='/payment/edit?id={pay['id']}'>Editar</a>")
                    actions.append(f"<a class='button' href='/payment/delete?id={pay['id']}' onclick=\"return confirm('¿Eliminar pago?');\">Eliminar</a>")
                else:
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Editar</span>")
                    actions.append("<span class='button disabled' title='Disponible solo para administradores'>Eliminar</span>")
                body_parts.append(
                    f"<tr class='{pay_class}'>"
                    f"<td>{pay['id']}</td>"
                    f"<td>{format_currency(pay['amount'], project['currency'])}</td>"
                    f"<td>{html.escape(pay['date'])}</td>"
                    f"<td>{html.escape(pay['receiver_name'])}</td>"
                    f"<td>{deudas_txt}</td>"
                    f"<td>{' '.join(actions)}</td>"
                    f"</tr>"
                )
            body_parts.append('</table>')

        body_parts.append('<p><a class="button" href="/">Volver al listado</a></p>')
        self.respond(f"Proyecto {project['name']}", '\n'.join(body_parts))


    def handle_add_participant_form(self, project_id: int, error_message: Optional[str] = None) -> None:
        """Render form to add a participant to a project. If project is closed, fixed/variable will be forced to 0/none."""
        conn = get_db_connection()
        participants = conn.execute("SELECT id, name FROM participants ORDER BY name").fetchall()
        pr = conn.execute("SELECT id, is_open, status FROM projects WHERE id = ?", (project_id,)).fetchone()
        conn.close()

        closed = pr and pr['is_open'] == 0
        options = ''.join([f"<option value='{p['id']}'>{html.escape(p['name'])}</option>" for p in participants])
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ''
        note = ""
        if closed:
            note = "<p class='status-blue' style='padding:8px;border-radius:4px;'>El proyecto está cerrado: se agregará el participante con <strong>fijos/variables = 0</strong> (solo para deudas personales).</p>"

        body = f"""
        <h1>Agregar participante al proyecto</h1>
        {error_html}
        {note}
        <form method="post" action="/project/add_participant">
            <input type="hidden" name="project_id" value="{project_id}">
            <label for="participant_id">Seleccionar participante:</label><br>
            <select id="participant_id" name="participant_id" required>
                {options}
            </select><br><br>
            <fieldset>
                <legend>Compensación fija</legend>
                <label for="fixed_type">Tipo:</label><br>
                <select id="fixed_type" name="fixed_type">
                    <option value="none" selected>Ninguna</option>
                    <option value="fixed">Monto fijo</option>
                    <option value="absolute_percentage">Porcentaje absoluto (%)</option>
                </select><br>
                <label for="fixed_value">Valor:</label><br>
                <input type="number" step="0.01" id="fixed_value" name="fixed_value"><br>
            </fieldset><br>
            <fieldset>
                <legend>Compensación variable</legend>
                <label for="variable_type">Tipo:</label><br>
                <select id="variable_type" name="variable_type">
                    <option value="none" selected>Ninguna</option>
                    <option value="variable_percentage">Porcentaje variable (%)</option>
                    <option value="equitable_share">Resto equitativo</option>
                </select><br>
                <label for="variable_value">Valor:</label><br>
                <input type="number" step="0.01" id="variable_value" name="variable_value"><br>
            </fieldset><br>
            <input type="submit" value="Agregar participante">
        </form>
        <p><a class="button" href="/project?id={project_id}">Volver</a></p>
        """
        self.respond('Agregar participante', body)


    def handle_edit_project_participant_form(self, pp_id: int, error_message: Optional[str] = None) -> None:
        """Formulario para editar fijo/variable de un participante del proyecto (sólo con proyecto abierto)."""
        conn = get_db_connection()
        pp = conn.execute(
            "SELECT pp.*, p.name AS participant_name, pr.name AS project_name, pr.id AS project_id, pr.currency, pr.status, pr.is_open, pr.total_amount "
            "FROM project_participants pp "
            "JOIN participants p ON p.id = pp.participant_id "
            "JOIN projects pr ON pr.id = pp.project_id "
            "WHERE pp.id = ?",
            (pp_id,)
        ).fetchone()
        if not pp:
            conn.close()
            self.send_error(404, 'Participante del proyecto no encontrado')
            return

        # Estado del proyecto
        status = pp.get('status', 'open_collecting')
        is_open = pp['is_open'] == 1
        if not is_open:
            conn.close()
            self.handle_project_view(pp['project_id'], 'El proyecto no está abierto. No se puede editar la compensación.')
            return

        # Saldos fijos ya pagados a este participante (para evitar bajar por debajo)
        settled_fixed = conn.execute(
            "SELECT COALESCE(SUM(ds.amount),0.0) AS s FROM debt_settlements ds "
            "JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.project_id = ? AND d.to_participant_id = ? AND d.type = 'fixed'",
            (pp['project_id'], pp['participant_id'])
        ).fetchone()['s']

        conn.close()

        # Opciones preseleccionadas
        def sel(a, b): return "selected" if a == b else ""
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ""

        body = f"""
        <h1>Editar compensación</h1>
        {error_html}
        <p><strong>Proyecto:</strong> {html.escape(pp['project_name'])}</p>
        <p><strong>Participante:</strong> {html.escape(pp['participant_name'])}</p>
        <form method="post" action="/project/edit_participant">
            <input type="hidden" name="pp_id" value="{pp_id}">
            <fieldset>
                <legend>Compensación fija</legend>
                <label for="fixed_type">Tipo:</label><br>
                <select id="fixed_type" name="fixed_type">
                    <option value="none" {sel(pp['fixed_type'],'none')}>Ninguna</option>
                    <option value="fixed" {sel(pp['fixed_type'],'fixed')}>Monto fijo</option>
                    <option value="absolute_percentage" {sel(pp['fixed_type'],'absolute_percentage')}>Porcentaje absoluto (%)</option>
                </select><br>
                <label for="fixed_value">Valor:</label><br>
                <input type="number" step="0.01" id="fixed_value" name="fixed_value" value="{pp['fixed_value']}"><br>
                <p><em>Ya saldado en concepto fijo: {format_currency(settled_fixed, pp['currency'])}</em></p>
            </fieldset><br>
            <fieldset>
                <legend>Compensación variable</legend>
                <label for="variable_type">Tipo:</label><br>
                <select id="variable_type" name="variable_type">
                    <option value="none" {sel(pp['variable_type'],'none')}>Ninguna</option>
                    <option value="variable_percentage" {sel(pp['variable_type'],'variable_percentage')}>Porcentaje variable (%)</option>
                    <option value="equitable_share" {sel(pp['variable_type'],'equitable_share')}>Resto equitativo</option>
                </select><br>
                <label for="variable_value">Valor:</label><br>
                <input type="number" step="0.01" id="variable_value" name="variable_value" value="{pp['variable_value']}"><br>
            </fieldset><br>
            <input type="submit" value="Guardar cambios">
        </form>
        <p><a class="button" href="/project?id={pp['project_id']}">Volver</a></p>
        """
        self.respond('Editar compensación', body)

    def handle_edit_project_participant_post(self, data: Dict[str, Any]) -> None:
        """Guardar edición de fijo/variable para un participante del proyecto con validaciones:
        - Proyecto debe estar abierto (status open_* y is_open=1).
        - No puede haber settlements variables/equitativos (estructura congelada para esa parte).
        - No bajar el fijo propuesto por debajo de lo ya saldado como 'fixed'.
        - Respetar monto total del proyecto (fijos + gastos <= total).
        - Respetar suma de porcentajes variables <= 100.
        """
        try:
            pp_id = int(data.get('pp_id'))
        except Exception:
            self.send_error(400, 'ID inválido')
            return

        # Parse y normalización
        fixed_type = (data.get('fixed_type') or 'none')
        if fixed_type not in ('none','fixed','absolute_percentage'):
            fixed_type = 'none'
        variable_type = (data.get('variable_type') or 'none')
        if variable_type not in ('none','variable_percentage','equitable_share'):
            variable_type = 'none'

        def parse_float(v): 
            try:
                return float(v)
            except Exception:
                return 0.0
        fixed_value = parse_float(data.get('fixed_value'))
        variable_value = parse_float(data.get('variable_value'))

        conn = get_db_connection()
        # Traer contexto
        pp = conn.execute(
            "SELECT pp.*, pr.total_amount, pr.currency, pr.status, pr.is_open "
            "FROM project_participants pp JOIN projects pr ON pr.id = pp.project_id "
            "WHERE pp.id = ?",
            (pp_id,)
        ).fetchone()
        if not pp:
            conn.close()
            self.send_error(404, 'Participante del proyecto no encontrado')
            return

        project_id = pp['project_id']
        participant_id = pp['participant_id']
        is_open = pp['is_open'] == 1
        status = pp.get('status','open_collecting')

        # Validar proyecto abierto
        if not is_open or status not in ('open_collecting','open_ready'):
            conn.close()
            self.handle_project_view(project_id, 'El proyecto no está abierto para editar compensaciones.')
            return

        # Si existen settlements de variables/equitativos, no permitimos cambiar estructura variable
        var_settlements = conn.execute(
            "SELECT COUNT(*) AS cnt "
            "FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id "
            "WHERE d.project_id = ? AND d.type IN ('variable','equitable')",
            (project_id,)
        ).fetchone()['cnt']
        if var_settlements > 0:
            conn.close()
            self.handle_project_view(project_id, 'No se puede editar porque hay saldos variables/equitativos que congelan la estructura.')
            return

        # Ya saldado en fijo para este participante
        settled_fixed = conn.execute(
            "SELECT COALESCE(SUM(ds.amount),0.0) AS s FROM debt_settlements ds "
            "JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.project_id = ? AND d.to_participant_id = ? AND d.type = 'fixed'",
            (project_id, participant_id)
        ).fetchone()['s']

        # Propuesto fijo total para este participante
        if fixed_type == 'fixed':
            proposed_fixed_total_for_pp = fixed_value
        elif fixed_type == 'absolute_percentage':
            proposed_fixed_total_for_pp = pp['total_amount'] * (fixed_value / 100.0)
        else:
            proposed_fixed_total_for_pp = 0.0

        # No bajar por debajo de lo ya saldado como fijo
        eps = 1e-6
        if proposed_fixed_total_for_pp + eps < settled_fixed:
            conn.close()
            self.handle_edit_project_participant_form(pp_id, f'No se puede bajar el fijo por debajo de lo ya saldado: {settled_fixed:.2f}.')
            return

        # Validar que fijos + gastos no excedan total
        rows_fixed = conn.execute(
            "SELECT id, fixed_type, fixed_value FROM project_participants WHERE project_id = ? AND removed = 0",
            (project_id,)
        ).fetchall()
        # Suma de fijos de otros
        existing_fixed_total_others = 0.0
        for r in rows_fixed:
            if r['id'] == pp_id:
                continue
            if r['fixed_type'] == 'fixed':
                existing_fixed_total_others += r['fixed_value']
            elif r['fixed_type'] == 'absolute_percentage':
                existing_fixed_total_others += pp['total_amount'] * (r['fixed_value'] / 100.0)

        # Gastos existentes
        expenses_total = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS t FROM expenses WHERE project_id = ?",
            (project_id,)
        ).fetchone()['t']

        total_after = existing_fixed_total_others + proposed_fixed_total_for_pp + expenses_total
        if total_after > pp['total_amount'] + 1e-6:
            conn.close()
            self.handle_edit_project_participant_form(pp_id, 'Los fijos + gastos superarían el total del proyecto.')
            return

        # Validar porcentajes variables <= 100
        rows_var = conn.execute(
            "SELECT id, variable_type, variable_value FROM project_participants WHERE project_id = ? AND removed = 0",
            (project_id,)
        ).fetchall()
        sum_other_var_pct = 0.0
        for r in rows_var:
            if r['id'] == pp_id:
                continue
            if r['variable_type'] == 'variable_percentage':
                sum_other_var_pct += r['variable_value']

        this_var_pct = variable_value if variable_type == 'variable_percentage' else 0.0
        if sum_other_var_pct + this_var_pct > 100.0 + 1e-6:
            conn.close()
            self.handle_edit_project_participant_form(pp_id, 'La suma de porcentajes variables superaría el 100%.')
            return

        # Guardar cambios
        with conn:
            conn.execute(
                "UPDATE project_participants SET fixed_type = ?, fixed_value = ?, variable_type = ?, variable_value = ? WHERE id = ?",
                (fixed_type, fixed_value, variable_type, variable_value, pp_id)
            )
        conn.close()

        # Recalcular preservando saldos (usa tu recalculate_allocations que re-aplica settlements)
        self.recalculate_allocations(project_id)
        self.redirect(f"/project?id={project_id}")


    def handle_add_participant_post(self, data: Dict[str, Any]) -> None:
        """Agregar participante. Si el proyecto está cerrado, fuerza fijo/variable = none/0 (para deudas personales)."""
        try:
            project_id = int(data.get('project_id'))
            participant_id = int(data.get('participant_id'))
        except Exception:
            self.send_error(400, 'Datos de participante inválidos')
            return

        fixed_type = (data.get('fixed_type') or 'none')
        variable_type = (data.get('variable_type') or 'none')
        try:
            fixed_value = float(data.get('fixed_value') or 0.0)
        except Exception:
            fixed_value = 0.0
        try:
            variable_value = float(data.get('variable_value') or 0.0)
        except Exception:
            variable_value = 0.0

        # Normalizar tipos
        if fixed_type not in ('none', 'fixed', 'absolute_percentage'):
            fixed_type = 'none'
        if variable_type not in ('none', 'variable_percentage', 'equitable_share'):
            variable_type = 'none'

        conn = get_db_connection()
        pr = conn.execute("SELECT is_open, total_amount FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return
        is_open = pr['is_open'] == 1
        total_amount = pr['total_amount']

        # Si está cerrado: forzar a none/0 (no altera estructura)
        if not is_open:
            fixed_type, fixed_value = 'none', 0.0
            variable_type, variable_value = 'none', 0.0

        # Si existen saldos variables, NO permitir cambios de estructura (salvo none/0)
        settlements_count = conn.execute(
            """SELECT COUNT(*) AS cnt 
            FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id 
            WHERE d.project_id = ? AND d.type IN ('variable', 'equitable')""",
            (project_id,)
        ).fetchone()['cnt']
        if settlements_count > 0 and (fixed_type != 'none' or variable_type != 'none'):
            conn.close()
            self.handle_project_view(project_id, 
                'No se puede modificar la participación porque ya existen deudas variables saldadas. La estructura del proyecto está fija.')
            return

        # Validaciones solo si se asigna algo (>0) o porcentajes
        if fixed_type == 'absolute_percentage' and (fixed_value < 0 or fixed_value > 100):
            conn.close()
            self.handle_add_participant_form(project_id, 'El porcentaje absoluto debe estar entre 0 y 100')
            return
        if variable_type == 'variable_percentage' and (variable_value < 0 or variable_value > 100):
            conn.close()
            self.handle_add_participant_form(project_id, 'El porcentaje variable debe estar entre 0 y 100')
            return

        # Ya existe activo?
        existing = conn.execute(
            "SELECT * FROM project_participants WHERE project_id = ? AND participant_id = ? AND removed = 0",
            (project_id, participant_id)
        ).fetchone()
        if existing:
            conn.close()
            self.handle_project_view(project_id, 'El participante ya está asociado al proyecto.')
            return

        # Si se asigna fijo (>0) validar presupuesto y gastos
        if fixed_type in ('fixed', 'absolute_percentage') and fixed_value > 0:
            rows = conn.execute(
                "SELECT fixed_type, fixed_value FROM project_participants WHERE project_id = ? AND removed = 0",
                (project_id,)
            ).fetchall()
            existing_fixed_total = 0.0
            for row in rows:
                if row['fixed_type'] == 'fixed':
                    existing_fixed_total += row['fixed_value']
                elif row['fixed_type'] == 'absolute_percentage':
                    existing_fixed_total += row['fixed_value'] * total_amount / 100.0
            expenses_total = conn.execute(
                "SELECT COALESCE(SUM(amount), 0.0) AS total FROM expenses WHERE project_id = ?",
                (project_id,)
            ).fetchone()['total']
            proposed_fixed_total = fixed_value if fixed_type == 'fixed' else (fixed_value * total_amount / 100.0)
            if existing_fixed_total + expenses_total + proposed_fixed_total > total_amount + 1e-6:
                conn.close()
                self.handle_add_participant_form(project_id, 'Los montos fijos y gastos superarían el monto total del proyecto')
                return

        # Validar suma de variables <= 100 (solo si se asigna variable_percentage)
        if variable_type == 'variable_percentage' and variable_value > 0:
            rows_var = conn.execute(
                "SELECT variable_type, variable_value FROM project_participants WHERE project_id = ? AND removed = 0",
                (project_id,)
            ).fetchall()
            total_var_percent = sum(r['variable_value'] for r in rows_var if r['variable_type'] == 'variable_percentage')
            if total_var_percent + variable_value > 100.0 + 1e-6:
                conn.close()
                self.handle_add_participant_form(project_id, 'La suma de porcentajes variables superaría el 100%')
                return

        with conn:
            conn.execute(
                "INSERT INTO project_participants (project_id, participant_id, fixed_type, fixed_value, variable_type, variable_value, compensation_type, value) "
                "VALUES (?, ?, ?, ?, ?, ?, 'none', 0.0)",
                (project_id, participant_id, fixed_type, fixed_value, variable_type, variable_value)
            )
        conn.close()
        self.recalculate_allocations(project_id)
        self.redirect(f'/project?id={project_id}')

    def handle_remove_project_participant(self, project_id: int, pp_id: int) -> None:
        """Desasociar participante si NO tiene deudas saldadas en este proyecto.
        Permitido aunque existan pagos/gastos/deudas pendientes; luego se recalcula.
        Requiere que el proyecto esté abierto y que no existan saldos variables/equitativos (estructura congelada).
        """
        conn = get_db_connection()

        # Fila del participante-del-proyecto
        pp = conn.execute(
            "SELECT * FROM project_participants WHERE id = ? AND project_id = ?",
            (pp_id, project_id)
        ).fetchone()
        if not pp:
            conn.close()
            self.send_error(404, 'Participante de proyecto no encontrado')
            return

        pid = pp['participant_id']

        # El proyecto debe estar abierto
        pr = conn.execute("SELECT status, is_open FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return
        if pr['is_open'] == 0:
            conn.close()
            self.handle_project_view(project_id, 'El proyecto debe estar abierto para desasociar participantes.')
            return

        # Si hay saldos variables/equitativos en el proyecto, la estructura está congelada
        var_settlements = conn.execute(
            """SELECT COUNT(*) AS cnt
               FROM debt_settlements ds
               JOIN debts d ON ds.debt_id = d.id
               WHERE d.project_id = ? AND d.type IN ('variable','equitable')""",
            (project_id,)
        ).fetchone()['cnt']
        if var_settlements > 0:
            conn.close()
            self.handle_project_view(project_id,
                'No se puede desasociar porque ya existen saldos variables/equitativos en el proyecto (estructura congelada).')
            return

        # Bloquear solo si ESTE participante tiene deudas saldadas (de cualquier tipo)
        has_any_settlements_for_pp = conn.execute(
            """SELECT COUNT(*) AS cnt
               FROM debt_settlements ds
               JOIN debts d ON ds.debt_id = d.id
               WHERE d.project_id = ? AND (d.from_participant_id = ? OR d.to_participant_id = ?)""",
            (project_id, pid, pid)
        ).fetchone()['cnt'] > 0
        if has_any_settlements_for_pp:
            conn.close()
            self.handle_project_view(project_id,
                'No se puede desasociar a este participante porque ya tiene deudas saldadas en este proyecto.')
            return

        # Marcar como removido (no redistribuimos % variables; simplemente desaparece su %)
        with conn:
            conn.execute("UPDATE project_participants SET removed = 1 WHERE id = ?", (pp_id,))

        conn.close()
        # Recalcular todo: su fijo sale del total_fixed -> sube el variable_pool.
        # Los que tienen % variable conservan su %, y el resto equitativo toma el sobrante.
        self.recalculate_allocations(project_id)
        self.redirect(f'/project?id={project_id}')



    def handle_project_close(self, project_id: int) -> None:
        """Pasar a 'closed_settle': no se edita más, se pueden saldar variables."""
        conn = get_db_connection()
        with conn:
            conn.execute("UPDATE projects SET status = 'closed_settle', is_open = 0 WHERE id = ?", (project_id,))
        conn.close()
        self.redirect(f'/project?id={project_id}')

    def handle_project_open(self, project_id: int) -> None:
        """Reabrir sólo si NO hay settlements registrados."""
        conn = get_db_connection()
        # ¿Hay cualquier settlement en el proyecto?
        has_var_settlements = conn.execute(
            "SELECT COUNT(*) AS cnt "
            "FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id "
            "WHERE d.project_id = ? AND d.type IN ('variable','equitable')",
            (project_id,)
        ).fetchone()['cnt'] > 0

        if has_var_settlements:
            conn.close()
            # Mostrar mensaje claro en la vista del proyecto
            self.handle_project_view(project_id,
                'No se puede abrir el proyecto porque ya existen saldos registrados. '
                'Esto congeló la estructura; podés seguir saldando en estado Cerrado.')
            return

        with conn:
            conn.execute("UPDATE projects SET status = 'open_collecting', is_open = 1 WHERE id = ?", (project_id,))
        conn.close()
        # Ajustar a open_ready si ya están todos los pagos
        self.update_project_status(project_id)
        self.redirect('/?opened=1')



    def handle_project_delete(self, project_id: int) -> None:
        """Delete a project and all associated records."""
        conn = get_db_connection()
        with conn:
            # Delete debts settlements first (or via cascade) -> we remove in order to maintain referential integrity
            debt_ids = [row['id'] for row in conn.execute("SELECT id FROM debts WHERE project_id = ?", (project_id,)).fetchall()]
            for d_id in debt_ids:
                conn.execute("DELETE FROM debt_settlements WHERE debt_id = ?", (d_id,))
            # Delete debts
            conn.execute("DELETE FROM debts WHERE project_id = ?", (project_id,))
            # Delete expenses
            conn.execute("DELETE FROM expenses WHERE project_id = ?", (project_id,))
            # Delete payments
            conn.execute("DELETE FROM payments WHERE project_id = ?", (project_id,))
            # Delete project participants
            conn.execute("DELETE FROM project_participants WHERE project_id = ?", (project_id,))
            # Finally delete project
            conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        conn.close()
        self.redirect('/')

    def handle_edit_participant_form(self, participant_id: int) -> None:
        """Render form to edit participant details."""
        conn = get_db_connection()
        participant = conn.execute(
            "SELECT * FROM participants WHERE id = ?",
            (participant_id,)
        ).fetchone()
        conn.close()
        if not participant:
            self.send_error(404, 'Participante no encontrado')
            return
        # Build the form with existing values
        body = f"""
        <h1>Editar participante</h1>
        <form method="post" action="/participant/edit">
            <input type="hidden" name="id" value="{participant_id}">
            <label for="name">Nombre (único):</label><br>
            <input type="text" id="name" name="name" value="{html.escape(participant['name'])}" required><br>
            <label for="email">Email:</label><br>
            <input type="email" id="email" name="email" value="{html.escape(participant.get('email') or '')}"><br>
            <label for="dni">DNI:</label><br>
            <input type="text" id="dni" name="dni" value="{html.escape(participant.get('dni') or '')}"><br>
            <label for="cuil">CUIL:</label><br>
            <input type="text" id="cuil" name="cuil" value="{html.escape(participant.get('cuil') or '')}"><br>
            <label for="phone">Teléfono:</label><br>
            <input type="text" id="phone" name="phone" value="{html.escape(participant.get('phone') or '')}"><br>
            <label for="alias">Alias bancario:</label><br>
            <input type="text" id="alias" name="alias" value="{html.escape(participant.get('alias') or '')}"><br>
            <fieldset>
                <legend>Monotributo (opcional)</legend>
                <label for="monotributo_annual_cost">Monto anual que paga por monotributo:</label><br>
                <input type="number" step="0.01" id="monotributo_annual_cost" name="monotributo_annual_cost" value="{html.escape(str(participant.get('monotributo_annual_cost') or 0.0))}"><br>
                <label for="monotributo_annual_income_limit">Ingreso anual máximo permitido por monotributo:</label><br>
                <input type="number" step="0.01" id="monotributo_annual_income_limit" name="monotributo_annual_income_limit" value="{html.escape(str(participant.get('monotributo_annual_income_limit') or 0.0))}"><br>
            </fieldset>
            <input type="submit" value="Guardar cambios">
        </form>
        <p><a class="button" href="/participants">Volver</a></p>
        """
        self.respond('Editar participante', body)

    def handle_edit_participant_post(self, data: Dict[str, Any]) -> None:
        """Process update of participant details."""
        participant_id = int(data.get('id'))
        name = data.get('name', '').strip()
        if not name:
            self.send_error(400, 'Nombre requerido')
            return
        email = data.get('email', '').strip() or None
        dni = data.get('dni', '').strip() or None
        cuil = data.get('cuil', '').strip() or None
        phone = data.get('phone', '').strip() or None
        alias = data.get('alias', '').strip() or None
        conn = get_db_connection()
        try:
            with conn:
                conn.execute(
                    "UPDATE participants SET name = ?, email = ?, dni = ?, cuil = ?, phone = ?, alias = ?, monotributo_annual_cost = ?, monotributo_annual_income_limit = ? WHERE id = ?",
                    (name, email, dni, cuil, phone, alias,
                    float(data.get('monotributo_annual_cost') or 0.0),
                    float(data.get('monotributo_annual_income_limit') or 0.0),
                    participant_id)
                )
        except sqlite3.IntegrityError:
            conn.close()
            self.send_error(400, 'El nombre ya existe')
            return
        conn.close()
        self.redirect('/participants')

    def handle_delete_participant(self, participant_id: int) -> None:
        """Delete a participant if not referenced by any project. Prevent deletion if used."""
        conn = get_db_connection()
        # Check if participant is associated with any project or payment/expense/debt
        references = 0
        # project_participants
        references += conn.execute("SELECT COUNT(*) AS cnt FROM project_participants WHERE participant_id = ?", (participant_id,)).fetchone()['cnt']
        # payments
        references += conn.execute("SELECT COUNT(*) AS cnt FROM payments WHERE receiver_id = ? OR invoice_payer_id = ?", (participant_id, participant_id)).fetchone()['cnt']
        # expenses
        references += conn.execute("SELECT COUNT(*) AS cnt FROM expenses WHERE participant_id = ?", (participant_id,)).fetchone()['cnt']
        # debts (from and to)
        references += conn.execute("SELECT COUNT(*) AS cnt FROM debts WHERE from_participant_id = ? OR to_participant_id = ?", (participant_id, participant_id)).fetchone()['cnt']
        if references > 0:
            conn.close()
            self.send_error(400, 'No se puede eliminar el participante porque tiene registros asociados')
            return
        with conn:
            conn.execute("DELETE FROM participants WHERE id = ?", (participant_id,))
        conn.close()
        self.redirect('/participants')

    # Expense editing and deletion
    def handle_edit_expense_form(self, expense_id: int) -> None:
        """Render form to edit a project expense. Only description and date can be edited."""
        conn = get_db_connection()
        exp = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        conn.close()
        if not exp:
            self.send_error(404, 'Gasto no encontrado')
            return
        body = f"""
        <h1>Editar gasto</h1>
        <form method='post' action='/expense/edit'>
            <input type='hidden' name='id' value='{expense_id}'>
            <p><strong>Monto:</strong> {format_currency(exp['amount'], '')}</p>
            <label for='description'>Descripción:</label><br>
            <input type='text' id='description' name='description' value='{html.escape(exp.get('description') or '')}' required><br>
            <label for='date'>Fecha:</label><br>
            <input type='date' id='date' name='date' value='{html.escape(exp['date'])}' required><br>
            <input type='submit' value='Guardar cambios'>
        </form>
        <p><a class='button' href='/project?id={exp['project_id']}'>Volver al proyecto</a></p>
        """
        self.respond('Editar gasto', body)

    def handle_edit_expense_post(self, data: Dict[str, Any]) -> None:
        """Process editing of an expense (description and date only)."""
        expense_id = int(data.get('id'))
        description = data.get('description', '').strip()
        date = data.get('date', '').strip()
        if not description or not date:
            self.send_error(400, 'Descripción y fecha requeridas')
            return
        conn = get_db_connection()
        exp = conn.execute("SELECT project_id FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if not exp:
            conn.close()
            self.send_error(404, 'Gasto no encontrado')
            return
        with conn:
            conn.execute(
                "UPDATE expenses SET description = ?, date = ? WHERE id = ?",
                (description, date, expense_id)
            )
        project_id = exp['project_id']
        conn.close()
        # Editing description/date does not change allocations; no need to recalculate
        self.redirect(f"/project?id={project_id}")

    def handle_delete_expense(self, expense_id: int) -> None:
        """Eliminar un gasto si NO tiene saldos (settlements); luego recalcular preservando los saldos existentes."""
        conn = get_db_connection()
        exp = conn.execute(
            "SELECT id, project_id FROM expenses WHERE id = ?",
            (expense_id,)
        ).fetchone()
        if not exp:
            conn.close()
            self.send_error(404, 'Gasto no encontrado')
            return

        project_id = exp['project_id']

        # ¿Este gasto tiene saldos (settlements) asociados?
        has_settlements = conn.execute(
            "SELECT COUNT(*) AS cnt "
            "FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id "
            "WHERE d.expense_id = ?",
            (expense_id,)
        ).fetchone()['cnt']

        if has_settlements > 0:
            conn.close()
            self.handle_project_view(
                project_id,
                'No se puede eliminar este gasto porque ya tiene saldos registrados.'
            )
            return

        # Borrar el gasto
        with conn:
            conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
        conn.close()

        # Recalcular todo el proyecto preservando saldos (usá la versión nueva de recalculate_allocations)
        self.recalculate_allocations(project_id)
        self.redirect(f"/project?id={project_id}")

    def handle_restructure_expense_form(self, expense_id: int) -> None:
        """Mostrar formulario para reestructurar un gasto en 'closed_settle' si no tiene saldos."""
        conn = get_db_connection()
        exp = conn.execute(
            "SELECT e.id, e.project_id, e.participant_id AS spender_id, e.amount, e.description, e.date, p.name AS spender_name "
            "FROM expenses e JOIN participants p ON e.participant_id = p.id WHERE e.id = ?",
            (expense_id,)
        ).fetchone()
        if not exp:
            conn.close()
            self.send_error(404, 'Gasto no encontrado')
            return

        project = conn.execute("SELECT id, name, status, currency FROM projects WHERE id = ?", (exp['project_id'],)).fetchone()
        if not project:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return

        # Solo en 'closed_settle'
        if project.get('status') != 'closed_settle':
            conn.close()
            self.handle_project_view(exp['project_id'], 'Solo se puede reestructurar en "Cerrado - listo para saldar".')
            return

        # No permitir si ya hubo saldos sobre este gasto
        has_settlements = conn.execute(
            "SELECT COUNT(*) AS cnt FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id WHERE d.expense_id = ?",
            (expense_id,)
        ).fetchone()['cnt']
        if has_settlements > 0:
            conn.close()
            self.handle_project_view(exp['project_id'], 'No se puede reestructurar un gasto que ya tiene saldos.')
            return

        # Participantes del proyecto (activos)
        parts = conn.execute(
            "SELECT pp.participant_id AS id, p.name FROM project_participants pp "
            "JOIN participants p ON p.id = pp.participant_id "
            "WHERE pp.project_id = ? AND pp.removed = 0 ORDER BY p.name",
            (exp['project_id'],)
        ).fetchall()
        conn.close()

        n = max(1, len(parts))
        default_pct = round(100.0 / n, 4)

        rows = []
        for pr in parts:
            rows.append(
                f"<tr><td>{html.escape(pr['name'])}</td>"
                f"<td><input type='number' step='0.01' name='percent_{pr['id']}' value='{default_pct}'></td></tr>"
            )

        body = (
            f"<h1>Reestructurar gasto #{exp['id']}</h1>"
            f"<p><strong>Proyecto:</strong> {html.escape(project['name'])}</p>"
            f"<p><strong>Gasto:</strong> {html.escape(exp.get('description') or '')} — {format_currency(exp['amount'], project['currency'])} — {html.escape(exp['date'])}</p>"
            f"<p><strong>Hecho por:</strong> {html.escape(exp['spender_name'])}</p>"
            "<p>Indicá los porcentajes a asignar a cada participante (se normalizan para sumar 100%).</p>"
            "<form method='post' action='/expense/restructure'>"
            f"<input type='hidden' name='expense_id' value='{exp['id']}'>"
            "<table><tr><th>Participante</th><th>% del gasto</th></tr>"
            + "".join(rows) +
            "</table>"
            "<input type='submit' value='Aplicar reestructuración'>"
            "</form>"
            f"<p><a class='button' href='/project?id={exp['project_id']}'>Volver</a></p>"
        )
        self.respond('Reestructurar gasto', body)

    def handle_restructure_expense_post(self, data: Dict[str, Any]) -> None:
        """Aplicar reestructuración: reemplaza deudas de un gasto por N deudas según porcentajes, por cada pago involucrado."""
        try:
            expense_id = int(data.get('expense_id'))
        except Exception:
            self.send_error(400, 'Parámetros inválidos')
            return

        conn = get_db_connection()
        exp = conn.execute(
            "SELECT id, project_id, participant_id AS spender_id FROM expenses WHERE id = ?",
            (expense_id,)
        ).fetchone()
        if not exp:
            conn.close()
            self.send_error(404, 'Gasto no encontrado')
            return

        project = conn.execute("SELECT id, status FROM projects WHERE id = ?", (exp['project_id'],)).fetchone()
        if not project:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return

        # Solo en 'closed_settle'
        if project.get('status') != 'closed_settle':
            conn.close()
            self.handle_project_view(exp['project_id'], 'Solo se puede reestructurar en "Cerrado - listo para saldar".')
            return

        # No permitir si ya hubo saldos sobre este gasto
        has_settlements = conn.execute(
            "SELECT COUNT(*) AS cnt FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id WHERE d.expense_id = ?",
            (expense_id,)
        ).fetchone()['cnt']
        if has_settlements > 0:
            conn.close()
            self.handle_project_view(exp['project_id'], 'No se puede reestructurar un gasto que ya tiene saldos.')
            return

        # Recolectar porcentajes enviados (participantes activos del proyecto)
        parts = conn.execute(
            "SELECT pp.participant_id AS id FROM project_participants pp "
            "WHERE pp.project_id = ? AND pp.removed = 0",
            (exp['project_id'],)
        ).fetchall()
        raw = []
        for pr in parts:
            key = f"percent_{pr['id']}"
            try:
                val = float(data.get(key, '') or 0.0)
            except Exception:
                val = 0.0
            if val < 0:
                val = 0.0
            raw.append((pr['id'], val))

        total = sum(v for _, v in raw)
        if total <= 1e-9:
            conn.close()
            self.handle_project_view(exp['project_id'], 'Debés asignar porcentajes mayores a 0%.')
            return

        # Normalizar a 100%
        shares = [(pid, v / total) for (pid, v) in raw]

        # Obtener TODAS las deudas actuales del gasto (no saldadas)
        debt_rows = conn.execute(
            "SELECT id, payment_id, from_participant_id, to_participant_id, amount, settled_amount "
            "FROM debts WHERE expense_id = ? AND type = 'expense'",
            (expense_id,)
        ).fetchall()

        # Seguridad: si alguna tuviera settled_amount > 0, abortar (no debería ocurrir por chequeo previo)
        for d in debt_rows:
            if d['settled_amount'] > 1e-9:
                conn.close()
                self.handle_project_view(exp['project_id'], 'El gasto tiene saldos registrados; no se puede reestructurar.')
                return

        # Eliminar deudas actuales del gasto y crear nuevas por cada pago involucrado distribuidas por 'shares'
        with conn:
            # Borrar (no hay settlements por chequeo previo)
            conn.execute("DELETE FROM debts WHERE expense_id = ? AND type = 'expense'", (expense_id,))

            # Crear nuevas: por cada deuda original (que representaba un pago específico), la repartimos
            for d in debt_rows:
                for (pid, weight) in shares:
                    new_amount = d['amount'] * weight
                    if new_amount <= 1e-9:
                        continue
                    conn.execute(
                        "INSERT INTO debts (project_id, payment_id, from_participant_id, to_participant_id, amount, type, settled_amount, expense_id) "
                        "VALUES (?, ?, ?, ?, ?, 'expense', 0.0, ?)",
                        (exp['project_id'], d['payment_id'], pid, exp['spender_id'], new_amount, expense_id)
                    )

        conn.close()
        # Actualizar estado por si cambia algo (no debería pasar a 'finished' salvo que no quedaran deudas)
        self.update_project_status(exp['project_id'])
        self.redirect(f"/project?id={exp['project_id']}")


    # Payment editing and deletion
    def handle_edit_payment_form(self, payment_id: int) -> None:
        """Render form to edit a payment. Only date and receiver can be changed."""
        conn = get_db_connection()
        pay = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        participants = conn.execute(
            "SELECT id, name, monotributo_annual_cost, monotributo_annual_income_limit FROM participants ORDER BY name"
        ).fetchall()
        conn.close()
        if not pay:
            self.send_error(404, 'Pago no encontrado')
            return
        options_receiver = ''.join([
            f"<option value='{p['id']}' {'selected' if p['id'] == pay['receiver_id'] else ''}>{html.escape(p['name'])}</option>"
            for p in participants
        ])
        # Para invoice payer: incluir data-attributes y mantener selección
        options_invoice = "<option value=''>-- Ninguno --</option>" + ''.join([
            f"<option value='{p['id']}' "
            f"{'selected' if (pay['invoice_payer_id'] == p['id']) else ''} "
            f"data-annual-cost='{p.get('monotributo_annual_cost',0.0):.2f}' "
            f"data-annual-income-limit='{p.get('monotributo_annual_income_limit',0.0):.2f}'>"
            f"{html.escape(p['name'])}</option>"
            for p in participants
        ])
        # Pre-fill invoice fields
        inv_cost_total = '' if pay['invoice_cost_total'] is None else pay['invoice_cost_total']
        inv_max_income = '' if pay['invoice_max_income'] is None else pay['invoice_max_income']
        body = f"""
        <h1>Editar pago</h1>
        <form method='post' action='/payment/edit'>
            <input type='hidden' name='id' value='{payment_id}'>
            <p><strong>Monto:</strong> {format_currency(pay['amount'], '')}</p>
            <label for='receiver_id'>Recibido por:</label><br>
            <select id='receiver_id' name='receiver_id' required>{options_receiver}</select><br>
            <label for='date'>Fecha:</label><br>
            <input type='date' id='date' name='date' value='{html.escape(pay['date'])}' required><br>
            <fieldset style='border:1px solid #ccc; padding:10px; margin-top:10px;'>
                <legend>Facturación (opcional)</legend>
                <label for='invoice_payer_id'>Facturado por (participante):</label><br>
                <select id='invoice_payer_id' name='invoice_payer_id'>{options_invoice}</select><br>
                <label for='invoice_cost_total'>Costo total del monotributo:</label><br>
                <input type='number' step='0.01' id='invoice_cost_total' name='invoice_cost_total' value='{inv_cost_total}'><br>
                <label for='invoice_max_income'>Ingreso máximo del monotributo:</label><br>
                <input type='number' step='0.01' id='invoice_max_income' name='invoice_max_income' value='{inv_max_income}'><br>
            </fieldset>
            <script>
            (function() {{
                const invoicePayer = document.getElementById('invoice_payer_id');
                const costInput = document.getElementById('invoice_cost_total');
                const incomeInput = document.getElementById('invoice_max_income');

                function updateDefaults() {{
                    const selected = invoicePayer.options[invoicePayer.selectedIndex];
                    if (!selected || !selected.value) {{
                        return;
                    }}
                    const annualCost = selected.getAttribute('data-annual-cost');
                    const annualIncome = selected.getAttribute('data-annual-income-limit');
                    if (costInput && (!costInput.value || costInput.value === '')) {{
                        costInput.value = annualCost || '';
                    }}
                    if (incomeInput && (!incomeInput.value || incomeInput.value === '')) {{
                        incomeInput.value = annualIncome || '';
                    }}
                }}

                invoicePayer.addEventListener('change', updateDefaults);
                document.addEventListener('DOMContentLoaded', updateDefaults);
            }})();
            </script>
            <input type='submit' value='Guardar cambios'>
        </form>
        <p><a class='button' href='/project?id={pay['project_id']}'>Volver al proyecto</a></p>
        """
        self.respond('Editar pago', body)

    def handle_edit_payment_post(self, data: Dict[str, Any]) -> None:
        """Process editing of payment (date and receiver only). Only allowed if payment has no debts."""
        payment_id = int(data.get('id'))
        receiver_id = int(data.get('receiver_id'))
        date = data.get('date', '').strip()
        if not date:
            self.send_error(400, 'Fecha requerida')
            return
        
        conn = get_db_connection()
        pay = conn.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if not pay:
            conn.close()
            self.send_error(404, 'Pago no encontrado')
            return
        project_id = pay['project_id']
        
        # --- INICIO DE LA MODIFICACIÓN ---
        settlements_count = conn.execute(
            """SELECT COUNT(*) AS cnt 
               FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id 
               WHERE d.project_id = ? AND d.type IN ('variable', 'equitable')""",
            (project_id,)
        ).fetchone()['cnt']
        
        if settlements_count > 0:
            conn.close()
            self.handle_project_view(project_id, 
                'No se puede editar un pago porque ya existen deudas variables saldadas. La estructura del proyecto está fija.')
            return
        # --- FIN DE LA MODIFICACIÓN ---

        # Parse invoice fields
        invoice_payer_id_raw = data.get('invoice_payer_id', '')
        new_invoice_payer_id = int(invoice_payer_id_raw) if invoice_payer_id_raw else None
        invoice_cost_total_raw = data.get('invoice_cost_total')
        invoice_max_income_raw = data.get('invoice_max_income')
        new_invoice_cost_total = float(invoice_cost_total_raw) if invoice_cost_total_raw else None
        new_invoice_max_income = float(invoice_max_income_raw) if invoice_max_income_raw else None
        # Payment amount is fixed; use existing amount
        payment_amount = pay['amount']
        new_invoice_cost = None
        if new_invoice_payer_id is not None and new_invoice_cost_total is not None and new_invoice_max_income is not None and new_invoice_max_income > 0:
            new_invoice_cost = new_invoice_cost_total * (payment_amount / new_invoice_max_income)
        # Get previous invoice values
        old_invoice_cost = pay['invoice_cost']
        old_invoice_payer_id = pay['invoice_payer_id']
        old_invoice_date = pay['date']
        # Update payment record
        with conn:
            conn.execute(
                "UPDATE payments SET receiver_id = ?, date = ?, invoice_payer_id = ?, invoice_cost_total = ?, invoice_max_income = ?, invoice_cost = ? WHERE id = ?",
                (receiver_id, date, new_invoice_payer_id, new_invoice_cost_total, new_invoice_max_income, new_invoice_cost, payment_id)
            )
            # Adjust invoice expense if needed
            # 1. If old invoice existed but new one does not => delete expense
            if old_invoice_cost is not None and new_invoice_cost is None:
                # Find matching expense
                exp = conn.execute(
                    "SELECT id FROM expenses WHERE project_id = ? AND participant_id = ? AND amount = ? AND description = 'Costo de monotributo (factura)' AND date = ?",
                    (project_id, old_invoice_payer_id, old_invoice_cost, old_invoice_date)
                ).fetchone()
                if exp:
                    conn.execute("DELETE FROM expenses WHERE id = ?", (exp['id'],))
            # 2. If new invoice exists but old did not => insert new expense
            elif old_invoice_cost is None and new_invoice_cost is not None:
                conn.execute(
                    "INSERT INTO expenses (project_id, participant_id, amount, description, date) VALUES (?, ?, ?, ?, ?)",
                    (project_id, new_invoice_payer_id, new_invoice_cost, 'Costo de monotributo (factura)', date)
                )
            # 3. Both exist => update existing expense if changed (amount, participant or date)
            elif old_invoice_cost is not None and new_invoice_cost is not None:
                # Find the old expense
                exp = conn.execute(
                    "SELECT id FROM expenses WHERE project_id = ? AND participant_id = ? AND amount = ? AND description = 'Costo de monotributo (factura)' AND date = ?",
                    (project_id, old_invoice_payer_id, old_invoice_cost, old_invoice_date)
                ).fetchone()
                if exp:
                    conn.execute(
                        "UPDATE expenses SET participant_id = ?, amount = ?, date = ? WHERE id = ?",
                        (new_invoice_payer_id, new_invoice_cost, date, exp['id'])
                    )
                else:
                    # If not found, insert new expense
                    conn.execute(
                        "INSERT INTO expenses (project_id, participant_id, amount, description, date) VALUES (?, ?, ?, ?, ?)",
                        (project_id, new_invoice_payer_id, new_invoice_cost, 'Costo de monotributo (factura)', date)
                    )

        # --- INICIO DE LA MODIFICACIÓN ---
        conn.close()
        self.recalculate_allocations(project_id)
        self.redirect(f"/project?id={project_id}")
        # --- FIN DE LA MODIFICACIÓN ---

    def handle_delete_payment(self, payment_id: int) -> None:
        """Delete a payment if it has no debts or invoice expense allocations."""
        conn = get_db_connection()
        pay = conn.execute("SELECT project_id FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if not pay:
            conn.close()
            self.send_error(404, 'Pago no encontrado')
            return
        project_id = pay['project_id']
        
        # --- INICIO DE LA MODIFICACIÓN ---
        # Reemplazamos el chequeo original por uno más específico.
        # No se puede eliminar un pago si ya se saldaron deudas variables,
        # porque esas deudas dependen de TODOS los pagos.
        settlements_count = conn.execute(
            """SELECT COUNT(*) AS cnt 
               FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id 
               WHERE d.project_id = ? AND d.type IN ('variable', 'equitable')""",
            (project_id,)
        ).fetchone()['cnt']

        if settlements_count > 0:
            conn.close()
            # Cannot delete payment with settled variable debts
            self.handle_project_view(project_id, 'No se puede eliminar un pago porque ya existen deudas variables saldadas. La estructura del proyecto está fija.')
            return
        # --- FIN DE LA MODIFICACIÓN ---

        # Es seguro eliminar porque el recálculo se encargará de borrar las deudas asociadas.
        with conn:
            # Solo necesitamos borrar el pago. El recálculo se encargará de las deudas.
            conn.execute("DELETE FROM payments WHERE id = ?", (payment_id,))
        
        # --- INICIO DE LA MODIFICACIÓN ---
        conn.close()
        self.recalculate_allocations(project_id)
        self.redirect(f"/project?id={project_id}")
        # --- FIN DE LA MODIFICACIÓN ---

    def handle_delete_settlement(self, settlement_id: int) -> None:
        """Delete a debt settlement, revert the settled amount on the debt, and refresh UI/state."""
        conn = get_db_connection()
        # Traemos el settlement + contexto de la deuda/pago/proyecto
        st = conn.execute(
            "SELECT ds.id, ds.amount, ds.debt_id, d.payment_id, d.project_id, d.type AS debt_type "
            "FROM debt_settlements ds "
            "JOIN debts d ON ds.debt_id = d.id "
            "WHERE ds.id = ?",
            (settlement_id,)
        ).fetchone()
        if not st:
            conn.close()
            self.send_error(404, 'Registro de saldo no encontrado')
            return

        project_id = st['project_id']
        payment_id = st['payment_id']
        debt_id = st['debt_id']
        debt_type = st['debt_type']
        amount = float(st['amount'] or 0.0)

        # Si es variable/equitativa y hay otros settlements de ese tipo en el proyecto, bloquear (estructura congelada)
        if debt_type in ('variable', 'equitable'):
            other_settlements_count = conn.execute(
                "SELECT COUNT(*) AS cnt "
                "FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id "
                "WHERE d.project_id = ? AND d.type IN ('variable','equitable') AND ds.id != ?",
                (project_id, settlement_id)
            ).fetchone()['cnt']
            if other_settlements_count > 0:
                conn.close()
                self.handle_project_view(
                    project_id,
                    'No se puede revertir este saldo variable porque existen otros que fijan la estructura del proyecto. Reviértalos en orden.'
                )
                return

        # Revertir: restar del settled_amount de la deuda y borrar el settlement
        with conn:
            conn.execute(
                "UPDATE debts "
                "SET settled_amount = CASE "
                "    WHEN settled_amount > ? THEN settled_amount - ? "
                "    ELSE 0.0 "
                "END "
                "WHERE id = ?",
                (amount, amount, debt_id)
            )
            conn.execute("DELETE FROM debt_settlements WHERE id = ?", (settlement_id,))

        conn.close()
        # Mantener contadores legacy y estado consistentes
        self.recalculate_allocations(project_id)
        self.update_project_status(project_id)
        # Volver a la pantalla del pago (donde estabas)
        self.redirect(f"/payment/debts?payment_id={payment_id}")

    def handle_add_expense_form(self, project_id: int, error_message: Optional[str] = None) -> None:
        """Render form to add an expense to a project. Optionally show an error message."""
        conn = get_db_connection()
        participants = conn.execute(
            "SELECT id, name FROM participants ORDER BY name"
        ).fetchall()
        conn.close()
        options = ''.join([
            f"<option value='{p['id']}'>{html.escape(p['name'])}</option>" for p in participants
        ])
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ''
        body = f"""
        <h1>Agregar gasto al proyecto</h1>
        {error_html}
        <form method="post" action="/project/add_expense">
            <input type="hidden" name="project_id" value="{project_id}">
            <label for="participant_id">Realizado por:</label><br>
            <select id="participant_id" name="participant_id" required>
                {options}
            </select><br>
            <label for="amount">Monto:</label><br>
            <input type="number" step="0.01" id="amount" name="amount" required><br>
            <label for="description">Descripción:</label><br>
            <input type="text" id="description" name="description" required><br>
            <label for="date">Fecha:</label><br>
            <input type="date" id="date" name="date" value="{datetime.date.today()}"><br>
            <input type="submit" value="Agregar gasto">
        </form>
        <p><a class="button" href="/project?id={project_id}">Volver</a></p>
        """
        self.respond('Agregar gasto', body)

    def handle_add_expense_post(self, data: Dict[str, Any]) -> None:
        """Process submission of an expense for a project."""
        project_id = int(data.get('project_id'))
        participant_id = int(data.get('participant_id'))
        amount = float(data.get('amount', '0') or 0)
        description = data.get('description', '').strip()
        if not description:
            # Show error message on form
            self.handle_add_expense_form(project_id, 'La descripción del gasto es obligatoria')
            return
        date = data.get('date', '').strip()
        if not date:
            date = datetime.date.today().isoformat()
        
        conn = get_db_connection()

        # --- INICIO DE LA MODIFICACIÓN ---
        settlements_count = conn.execute(
            """SELECT COUNT(*) AS cnt 
               FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id 
               WHERE d.project_id = ? AND d.type IN ('variable', 'equitable')""",
            (project_id,)
        ).fetchone()['cnt']
        
        if settlements_count > 0:
            conn.close()
            self.handle_project_view(project_id, 
                'No se puede agregar un gasto porque ya existen deudas variables saldadas. La estructura del proyecto está fija.')
            return
        # --- FIN DE LA MODIFICACIÓN ---
            
        # ensure project open
        project = conn.execute("SELECT is_open FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not project or project['is_open'] == 0:
            conn.close()
            self.handle_add_expense_form(project_id, 'El proyecto está cerrado, no se pueden añadir gastos')
            return
        # Validate that adding this expense does not exceed the project's total budget
        total_amount = conn.execute("SELECT total_amount FROM projects WHERE id = ?", (project_id,)).fetchone()['total_amount']
        rows_fixed = conn.execute(
            "SELECT fixed_type, fixed_value FROM project_participants WHERE project_id = ? AND removed = 0",
            (project_id,)
        ).fetchall()
        fixed_total = 0.0
        for row in rows_fixed:
            if row['fixed_type'] == 'fixed':
                fixed_total += row['fixed_value']
            elif row['fixed_type'] == 'absolute_percentage':
                fixed_total += row['fixed_value'] * total_amount / 100.0
        existing_expenses = conn.execute(
            "SELECT COALESCE(SUM(amount), 0.0) AS total FROM expenses WHERE project_id = ?",
            (project_id,)
        ).fetchone()['total']
        if fixed_total + existing_expenses + amount > total_amount + 1e-6:
            conn.close()
            self.handle_add_expense_form(project_id, 'El gasto excede el monto total disponible del proyecto')
            return
        with conn:
            conn.execute(
                "INSERT INTO expenses (project_id, participant_id, amount, description, date) VALUES (?, ?, ?, ?, ?)",
                (project_id, participant_id, amount, description, date)
            )
        
        # --- INICIO DE LA MODIFICACIÓN ---
        conn.close()
        self.recalculate_allocations(project_id)
        self.redirect(f'/project?id={project_id}')
        # --- FIN DE LA MODIFICACIÓN ---

    def handle_add_payment_form(self, project_id: int, error_message: Optional[str] = None) -> None:
        """Render form to add a payment (ingreso) to a project. Optionally display an error message."""
        conn = get_db_connection()
        participants = conn.execute(
            "SELECT id, name, monotributo_annual_cost, monotributo_annual_income_limit FROM participants ORDER BY name"
        ).fetchall()
        conn.close()
        receiver_options = ''.join([f"<option value='{p['id']}'>{html.escape(p['name'])}</option>" for p in participants])
        invoice_options = ''.join([
            f"<option value='{p['id']}' data-annual-cost='{p.get('monotributo_annual_cost',0.0):.2f}' "
            f"data-annual-income-limit='{p.get('monotributo_annual_income_limit',0.0):.2f}'>{html.escape(p['name'])}</option>"
            for p in participants
        ])
        error_html = f"<p class='error'>{html.escape(error_message)}</p>" if error_message else ''
        body = f"""
        <h1>Agregar ingreso (pago recibido)</h1>
        {error_html}
        <form method="post" action="/project/add_payment">
            <input type="hidden" name="project_id" value="{project_id}">
            <label for="receiver_id">Recibido por:</label><br>
            <select id="receiver_id" name="receiver_id" required>
                {receiver_options}
            </select><br>
            <label for="amount">Monto:</label><br>
            <input type="number" step="0.01" id="amount" name="amount" required><br>
            <label for="date">Fecha:</label><br>
            <input type="date" id="date" name="date" value="{datetime.date.today()}"><br>
            <fieldset style="border:1px solid #ccc; padding:10px; margin-top:10px;">
                <legend>Facturación (opcional)</legend>
                <p>Si este pago está facturado por un monotributista, indique quién factura y los datos de su monotributo. El costo proporcional se registrará como gasto del proyecto.</p>
                <label for="invoice_payer_id">Facturado por (participante):</label><br>
                <select id="invoice_payer_id" name="invoice_payer_id">
                    <option value="">-- Ninguno --</option>
                    {invoice_options}
                </select><br>
                <label for="invoice_cost_total">Costo del monotributo (lo que paga la persona en total):</label><br>
                <input type="number" step="0.01" id="invoice_cost_total" name="invoice_cost_total"><br>
                <label for="invoice_max_income">Ingresos máximos permitidos por el monotributo:</label><br>
                <input type="number" step="0.01" id="invoice_max_income" name="invoice_max_income"><br>
            </fieldset>
            <input type="submit" value="Agregar pago">
            <script>
            (function() {{
                const invoicePayer = document.getElementById('invoice_payer_id');
                const costInput = document.getElementById('invoice_cost_total');
                const incomeInput = document.getElementById('invoice_max_income');

                function updateDefaults() {{
                    const selected = invoicePayer.options[invoicePayer.selectedIndex];
                    if (!selected || !selected.value) {{
                        return;
                    }}
                    const annualCost = selected.getAttribute('data-annual-cost');
                    const annualIncome = selected.getAttribute('data-annual-income-limit');
                    if (costInput && (!costInput.value || costInput.value === '')) {{
                        costInput.value = annualCost || '';
                    }}
                    if (incomeInput && (!incomeInput.value || !incomeInput.value === '')) {{
                        incomeInput.value = annualIncome || '';
                    }}
                }}

                invoicePayer.addEventListener('change', updateDefaults);
                document.addEventListener('DOMContentLoaded', updateDefaults);
            }})();
            </script>

        </form>
        <p><a class="button" href="/project?id={project_id}">Volver</a></p>
        """
        self.respond('Agregar pago', body)

    def handle_add_payment_post(self, data: Dict[str, Any]) -> None:
        """Crea un pago SIN generar deudas automáticas. Si hay factura, registra el gasto. Redirige a la pantalla de asignación manual."""
        project_id = int(data.get('project_id'))
        receiver_id = int(data.get('receiver_id'))
        amount = float(data.get('amount', '0') or 0)
        date = data.get('date', '').strip() or datetime.date.today().isoformat()

        invoice_payer_id_raw = data.get('invoice_payer_id', '')
        invoice_payer_id = int(invoice_payer_id_raw) if invoice_payer_id_raw else None
        invoice_cost_total = data.get('invoice_cost_total')
        invoice_max_income = data.get('invoice_max_income')
        invoice_cost_total_f: Optional[float] = float(invoice_cost_total) if invoice_cost_total else None
        invoice_max_income_f: Optional[float] = float(invoice_max_income) if invoice_max_income else None

        # Costo proporcional de factura (si corresponde)
        invoice_cost: Optional[float] = None
        if invoice_payer_id is not None and invoice_cost_total_f and invoice_max_income_f and invoice_max_income_f > 0:
            invoice_cost = invoice_cost_total_f * (amount / invoice_max_income_f)

        conn = get_db_connection()

        # Proyecto debe estar abierto
        project = conn.execute("SELECT is_open FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not project or project['is_open'] == 0:
            conn.close()
            self.send_error(400, 'El proyecto está cerrado, no se pueden añadir pagos')
            return

        # No permitir superar el total del proyecto
        existing_payments_total = conn.execute(
            "SELECT COALESCE(SUM(amount), 0.0) AS total FROM payments WHERE project_id = ?",
            (project_id,)
        ).fetchone()['total']
        total_amount = conn.execute("SELECT total_amount FROM projects WHERE id = ?", (project_id,)).fetchone()['total_amount']
        if existing_payments_total + amount > total_amount + 1e-6:
            conn.close()
            self.handle_add_payment_form(project_id, error_message='El monto del pago supera el total restante por recibir del proyecto')
            return

        with conn:
            cur = conn.execute(
                "INSERT INTO payments (project_id, amount, date, receiver_id, invoice_payer_id, invoice_cost_total, invoice_max_income, invoice_cost) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (project_id, amount, date, receiver_id, invoice_payer_id, invoice_cost_total_f, invoice_max_income_f, invoice_cost)
            )
            payment_id = cur.lastrowid
            if invoice_cost is not None and invoice_cost > 0:
                conn.execute(
                    "INSERT INTO expenses (project_id, participant_id, amount, description, date) VALUES (?, ?, ?, ?, ?)",
                    (project_id, invoice_payer_id, invoice_cost, 'Costo de monotributo (factura)', date)
                )

        conn.close()
        # Estado (puede pasar a open_ready si ya juntaste todo)
        self.update_project_status(project_id)
        # Ir directo a asignar manualmente
        self.redirect(f'/payment/debts?payment_id={payment_id}')


    def handle_payment_settle_all_post(self, data: Dict[str, Any]) -> None:
        """Saldar de una TODOS los pendientes de este pago hacia un mismo destinatario,
        respetando el efectivo disponible dentro del pago.
        """
        try:
            payment_id = int(data.get('payment_id'))
            to_id = int(data.get('to_id'))
        except Exception:
            self.send_error(400, 'Parámetros inválidos')
            return

        conn = get_db_connection()
        pay = conn.execute("SELECT project_id, amount FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if not pay:
            conn.close()
            self.send_error(404, 'Pago no encontrado')
            return
        project_id = pay['project_id']
        pay_amount = float(pay['amount'] or 0.0)

        # Efectivo ya saldado en este pago
        total_settled_in_payment = conn.execute(
            "SELECT COALESCE(SUM(ds.amount),0.0) AS s "
            "FROM debt_settlements ds JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.payment_id = ?",
            (payment_id,)
        ).fetchone()['s'] or 0.0
        remaining_cash = max(pay_amount - float(total_settled_in_payment), 0.0)

        if remaining_cash <= 1e-9:
            conn.close()
            # Nada para saldar
            self.handle_payment_debts(payment_id, error_message="No hay efectivo disponible en este pago para saldar.")
            return

        # Deudas pendientes de este pago hacia ese destinatario (orden por id)
        debts = conn.execute(
            "SELECT id, amount, settled_amount "
            "FROM debts WHERE payment_id = ? AND to_participant_id = ? AND amount > settled_amount "
            "ORDER BY id",
            (payment_id, to_id)
        ).fetchall()

        if not debts:
            conn.close()
            self.handle_payment_debts(payment_id, error_message="No hay deudas pendientes para este destinatario en este pago.")
            return

        today = datetime.date.today().isoformat()
        with conn:
            for d in debts:
                if remaining_cash <= 1e-9:
                    break
                pending = float(d['amount']) - float(d['settled_amount'] or 0.0)
                if pending <= 1e-9:
                    continue
                apply_amt = min(pending, remaining_cash)
                if apply_amt <= 1e-9:
                    continue
                conn.execute("UPDATE debts SET settled_amount = settled_amount + ? WHERE id = ?", (apply_amt, d['id']))
                conn.execute("INSERT INTO debt_settlements (debt_id, amount, date) VALUES (?, ?, ?)", (d['id'], apply_amt, today))
                remaining_cash -= apply_amt

        conn.close()
        self.update_project_status(project_id)
        self.redirect(f"/payment/debts?payment_id={payment_id}")


    def handle_payment_settle_beneficiary_post(self, data: Dict[str, Any]) -> None:
        """Liquida todas las deudas de un pago para un beneficiario concreto."""
        try:
            payment_id = int(data.get('payment_id'))
            to_participant_id = int(data.get('to_participant_id'))
        except Exception:
            self.send_error(400, 'Parámetros inválidos')
            return

        conn = get_db_connection()
        pay = conn.execute("SELECT id, project_id FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if not pay:
            conn.close()
            self.send_error(404, 'Pago no encontrado')
            return

        debts = conn.execute(
            "SELECT id, amount, settled_amount FROM debts WHERE payment_id = ? AND to_participant_id = ?",
            (payment_id, to_participant_id)
        ).fetchall()

        today = datetime.date.today().isoformat()
        with conn:
            for d in debts:
                pending = (d['amount'] or 0.0) - (d['settled_amount'] or 0.0)
                if pending > 1e-9:
                    conn.execute(
                        "INSERT INTO debt_settlements (debt_id, amount, date) VALUES (?, ?, ?)",
                        (d['id'], pending, today)
                    )
                    conn.execute(
                        "UPDATE debts SET settled_amount = settled_amount + ? WHERE id = ?",
                        (pending, d['id'])
                    )
        conn.close()
        self.update_project_status(pay['project_id'])
        self.redirect(f"/payment/debts?payment_id={payment_id}")

    def handle_payment_debts(self, payment_id: int, error_message: Optional[str] = None) -> None:
        """Asignación manual desde un pago: crear deudas hacia PARTICIPANTES (comp) o GASTOS (expense),
        mostrar resumen por beneficiario y saldar todo/por beneficiario."""

        # --- soporte de ?error= y ?email_sent= en querystring ---
        email_success_msg = None
        email_error_msg = None
        if error_message is None:
            try:
                from urllib.parse import urlparse, parse_qs
                qs = parse_qs(urlparse(self.path).query or "")
                if 'error' in qs and qs['error']:
                    error_message = qs['error'][-1]
                if 'email_sent' in qs:
                    if qs['email_sent'][0] == 'yes' and 'email_msg' in qs:
                        email_success_msg = qs['email_msg'][-1]
                    elif qs['email_sent'][0] == 'no' and 'email_msg' in qs:
                        email_error_msg = qs['email_msg'][-1]
            except Exception:
                pass

        conn = get_db_connection()
        pay = conn.execute(
            "SELECT p.*, proj.currency, proj.name as project_name, proj.total_amount, proj.status as project_status, "
            "       rec.name AS receiver_name "
            "FROM payments p "
            "JOIN projects proj ON p.project_id = proj.id "
            "JOIN participants rec ON p.receiver_id = rec.id "
            "WHERE p.id = ?",
            (payment_id,)
        ).fetchone()
        if not pay:
            conn.close()
            self.send_error(404, 'Pago no encontrado')
            return

        project_id = pay['project_id']
        currency = pay['currency']
        is_open = (pay['project_status'] in ('open_collecting', 'open_ready'))

        # Disponible de este pago (independiente de si las deudas están saldadas o no)
        already_assigned_this_payment = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS t FROM debts WHERE payment_id = ?",
            (payment_id,)
        ).fetchone()['t'] or 0.0
        payment_left = max(pay['amount'] - already_assigned_this_payment, 0.0)

        # Participantes activos
        parts = conn.execute(
            "SELECT pp.id AS pp_id, pp.participant_id, p.name, pp.fixed_type, pp.fixed_value, pp.variable_type, pp.variable_value, pp.removed "
            "FROM project_participants pp JOIN participants p ON p.id = pp.participant_id "
            "WHERE pp.project_id = ? AND pp.removed = 0 ORDER BY p.name",
            (project_id,)
        ).fetchall()

        # Gastos
        expenses = conn.execute(
            "SELECT e.id, e.participant_id AS spender_id, p.name AS spender_name, e.description, e.amount, e.date "
            "FROM expenses e JOIN participants p ON p.id = e.participant_id "
            "WHERE e.project_id = ? ORDER BY e.id",
            (project_id,)
        ).fetchall()

        # Para calcular PROYECTADO (no depende de asignado/recibido)
        total_expenses_sum = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS t FROM expenses WHERE project_id = ?",
            (project_id,)
        ).fetchone()['t'] or 0.0
        total_amount = pay['total_amount']

        total_fixed_all = 0.0
        for pp in parts:
            if pp['fixed_type'] == 'fixed':
                total_fixed_all += pp['fixed_value']
            elif pp['fixed_type'] == 'absolute_percentage':
                total_fixed_all += total_amount * (pp['fixed_value']/100.0)

        variable_pool = max(total_amount - total_fixed_all - total_expenses_sum, 0.0)

        variable_total_amount = sum(
            (pp['variable_value']/100.0)*variable_pool
            for pp in parts if pp['variable_type']=='variable_percentage'
        )
        num_equitable = sum(1 for pp in parts if pp['variable_type']=='equitable_share')
        equitable_left = max(variable_pool - variable_total_amount, 0.0)
        equitable_each = equitable_left/num_equitable if num_equitable>0 else 0.0

        def projected_total_for(pp) -> float:
            fixed = 0.0
            if pp['fixed_type']=='fixed':
                fixed = pp['fixed_value']
            elif pp['fixed_type']=='absolute_percentage':
                fixed = total_amount*(pp['fixed_value']/100.0)
            var = 0.0
            if pp['variable_type']=='variable_percentage':
                var = (pp['variable_value']/100.0)*variable_pool
            elif pp['variable_type']=='equitable_share':
                var = equitable_each
            return max(fixed+var, 0.0)

        # Asignado/recibido global por participante (sólo deudas de compensación)
        assigned_by_participant = { }
        for row in conn.execute(
            "SELECT to_participant_id AS pid, COALESCE(SUM(amount),0.0) AS a "
            "FROM debts WHERE project_id = ? AND type = 'comp' GROUP BY to_participant_id",
            (project_id,)
        ):
            assigned_by_participant[row['pid']] = row['a'] or 0.0
        received_by_participant = { }
        for row in conn.execute(
            "SELECT d.to_participant_id AS pid, COALESCE(SUM(ds.amount),0.0) AS r "
            "FROM debt_settlements ds JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.project_id = ? AND d.type = 'comp' GROUP BY d.to_participant_id",
            (project_id,)
        ):
            received_by_participant[row['pid']] = row['r'] or 0.0

        # Asignado/recibido global por gasto
        assigned_by_expense, received_by_expense = {}, {}
        for row in conn.execute(
            "SELECT expense_id AS eid, COALESCE(SUM(amount),0.0) AS a "
            "FROM debts WHERE project_id = ? AND type = 'expense' AND expense_id IS NOT NULL GROUP BY expense_id",
            (project_id,)
        ):
            assigned_by_expense[row['eid']] = row['a'] or 0.0
        for row in conn.execute(
            "SELECT d.expense_id AS eid, COALESCE(SUM(ds.amount),0.0) AS r "
            "FROM debt_settlements ds JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.project_id = ? AND d.type = 'expense' AND d.expense_id IS NOT NULL GROUP BY d.expense_id",
            (project_id,)
        ):
            received_by_expense[row['eid']] = row['r'] or 0.0

        # Resumen por beneficiario (sólo ESTE pago)
        per_beneficiary = conn.execute(
            "SELECT d.to_participant_id AS pid, pt.name AS name, pt.alias AS alias, "
            "       COALESCE(SUM(d.amount),0.0) AS total_amount, "
            "       COALESCE(SUM(d.settled_amount),0.0) AS total_settled "
            "FROM debts d JOIN participants pt ON pt.id = d.to_participant_id "
            "WHERE d.payment_id = ? GROUP BY d.to_participant_id, pt.name, pt.alias ORDER BY pt.name",
            (payment_id,)
        ).fetchall()

        conn.close()

        write_access = self.has_write_access()

        # Proporción de cada participante según su PROYECTADO (atajo “% de proyecto” aplicado al PAGO)
        projected_sum = 0.0
        projected_map = {}
        for pp in parts:
            pr = projected_total_for(pp)
            projected_map[pp['participant_id']] = pr
            projected_sum += pr

        body: List[str] = []
        if error_message:
            body.append(f"<p class='error'>{html.escape(error_message)}</p>")
        if email_success_msg:
            body.append(f"<p class='success'>✓ Email enviado: {html.escape(email_success_msg)}</p>")
        if email_error_msg:
            body.append(f"<p class='error'>⚠ Error al enviar email: {html.escape(email_error_msg)}</p>")
        body.append(f"<h1>Deudas del pago #{payment_id}</h1>")
        body.append(f"<p><strong>Proyecto:</strong> {html.escape(pay['project_name'])}</p>")
        body.append(f"<p><strong>Monto del pago:</strong> {format_currency(pay['amount'], currency)} — "
                    f"<strong>Asignado:</strong> {format_currency(already_assigned_this_payment, currency)} — "
                    f"<strong>Disponible:</strong> {format_currency(payment_left, currency)}</p>")
        body.append(f"<p><strong>Recibido por:</strong> {html.escape(pay['receiver_name'])}</p>")
        if not is_open:
            body.append("<p class='status-blue' style='padding:8px;border-radius:4px;'>El proyecto está cerrado: no se pueden crear ni borrar deudas, sólo saldarlas.</p>")

        # ------- Resumen por beneficiario + acciones de saldar --------
        body.append("<h2>Resumen por beneficiario (este pago)</h2>")
        if not per_beneficiary:
            body.append("<p>Este pago aún no tiene deudas asignadas.</p>")
        else:
            any_pending = False
            body.append("<table><tr><th>Beneficiario</th><th>Alias</th><th>Asignado</th><th>Saldado</th><th>Pendiente</th><th>Acciones</th></tr>")
            for row in per_beneficiary:
                total = row['total_amount'] or 0.0
                settled = row['total_settled'] or 0.0
                pending = max(total - settled, 0.0)
                actions = []
                if pending > 1e-9:
                    any_pending = True
                    if write_access:
                        actions.append(
                            "<form method='post' action='/payment/settle_beneficiary' style='display:inline;'>"
                            f"<input type='hidden' name='payment_id' value='{payment_id}'>"
                            f"<input type='hidden' name='to_participant_id' value='{row['pid']}'>"
                            "<input type='submit' value='Saldar a esta persona'>"
                            "</form>"
                        )
                    else:
                        actions.append("<span class='button disabled' title='Disponible solo para administradores'>Saldar a esta persona</span>")
                body.append(
                    "<tr>"
                    f"<td>{html.escape(row['name'])}</td>"
                    f"<td>{html.escape(row.get('alias') or '—')}</td>"
                    f"<td>{format_currency(total, currency)}</td>"
                    f"<td>{format_currency(settled, currency)}</td>"
                    f"<td>{format_currency(pending, currency)}</td>"
                    f"<td>{' '.join(actions) if actions else '-'}</td>"
                    "</tr>"
                )
            body.append("</table>")
            if any_pending:
                if write_access:
                    body.append(
                        "<div style='margin-top:8px;'>"
                        "<form method='post' action='/payment/settle_all' onsubmit=\"return confirm('¿Saldar todas las deudas de este pago?');\">"
                        f"<input type='hidden' name='payment_id' value='{payment_id}'>"
                        "<input type='submit' value='Saldar TODO este pago'>"
                        "</form>"
                        "</div>"
                    )
                else:
                    body.append("<p><span class='button disabled' title='Disponible solo para administradores'>Saldar TODO este pago</span></p>")

        # ------- Tabla PARTICIPANTES --------
        body.append("<h2>Asignar a participantes</h2>")
        if not parts:
            body.append("<p>No hay participantes activos.</p>")
        else:
            body.append("<table><tr><th>Participante</th><th>Proyectado</th><th>Asignado</th><th>Recibido</th><th>Adeudado</th><th>Disponible (máx)</th><th>Crear deuda</th></tr>")
            for pp in parts:
                pid = pp['participant_id']
                name = pp['name']
                projected = projected_map.get(pid, 0.0)
                assigned = assigned_by_participant.get(pid, 0.0)
                received = received_by_participant.get(pid, 0.0)
                owed = max(assigned - received, 0.0)
                remaining_for_person = max(projected - assigned, 0.0)
                max_assign_now = min(payment_left, remaining_for_person) if is_open else 0.0

                pct_of_payment_from_project_share = (projected / projected_sum * 100.0) if projected_sum > 1e-9 else 0.0
                amount_enabled = is_open and payment_left > 1e-9 and remaining_for_person > 1e-9
                input_disabled_attr = "" if (amount_enabled and write_access) else "disabled"

                if write_access:
                    form_html = (
                        f"<form method='post' action='/payment/create_debt_participant' style='margin:0;'>"
                        f"<input type='hidden' name='payment_id' value='{payment_id}'>"
                        f"<input type='hidden' name='project_id' value='{project_id}'>"
                        f"<input type='hidden' name='participant_id' value='{pid}'>"
                        "<select name='units' style='width:160px;'>"
                        "<option value='abs'>Monto</option>"
                        "<option value='pct_payment'>% del pago</option>"
                        "<option value='pct_projected'>% de su proyectado</option>"
                        "</select> "
                        f"<input type='number' step='0.01' name='value' style='width:120px;' {input_disabled_attr}> "
                        f"<input type='submit' value='Crear' {input_disabled_attr}>"
                        "</form>"
                    )
                    shortcuts_html = (
                        "<div style='margin-top:4px;font-size:12px;opacity:.8;'>Atajos: "
                        f"<a href='#' onclick=\"var f=this.parentNode.previousElementSibling;f.elements['units'].value='abs';"
                        f"f.elements['value'].value='{max_assign_now:.2f}';return false;\">máximo</a> · "
                        f"<a href='#' onclick=\"var f=this.parentNode.previousElementSibling;f.elements['units'].value='pct_payment';"
                        f"f.elements['value'].value='{pct_of_payment_from_project_share:.6f}';return false;\">% de proyecto (aplicado al pago)</a> · "
                        f"<a href='#' onclick=\"var f=this.parentNode.previousElementSibling;f.elements['units'].value='pct_payment';"
                        f"f.elements['value'].value='100';return false;\">100% del pago</a>"
                        "</div>"
                    )
                    action_cell = f"<td>{form_html}{shortcuts_html}</td>"
                else:
                    action_cell = "<td><span class='button disabled' title='Disponible solo para administradores'>Crear deuda</span></td>"

                body.append(
                    "<tr>"
                    f"<td>{html.escape(name)}</td>"
                    f"<td>{format_currency(projected, currency)}</td>"
                    f"<td>{format_currency(assigned, currency)}</td>"
                    f"<td>{format_currency(received, currency)}</td>"
                    f"<td>{format_currency(owed, currency)}</td>"
                    f"<td>{format_currency(max_assign_now, currency)}</td>"
                    f"{action_cell}"
                    "</tr>"
                )
            body.append("</table>")

        # ------- Tabla GASTOS --------
        body.append("<h2>Asignar a gastos</h2>")
        if not expenses:
            body.append("<p>No hay gastos en el proyecto.</p>")
        else:
            body.append("<table><tr><th>ID</th><th>Descripción</th><th>Monto</th><th>Asignado</th><th>Recibido</th><th>Adeudado</th><th>Disponible (máx)</th><th>Crear deuda</th></tr>")
            for e in expenses:
                eid = e['id']
                total_g = e['amount']
                asg = assigned_by_expense.get(eid, 0.0)
                rec = received_by_expense.get(eid, 0.0)
                owed = max(asg - rec, 0.0)
                remaining_for_expense = max(total_g - asg, 0.0)
                max_assign_now = min(payment_left, remaining_for_expense) if is_open else 0.0
                amount_enabled = is_open and payment_left > 1e-9 and remaining_for_expense > 1e-9
                input_disabled_attr = "" if (amount_enabled and write_access) else "disabled"

                if write_access:
                    form_html = (
                        f"<form method='post' action='/payment/create_debt_expense' style='margin:0;'>"
                        f"<input type='hidden' name='payment_id' value='{payment_id}'>"
                        f"<input type='hidden' name='project_id' value='{project_id}'>"
                        f"<input type='hidden' name='expense_id' value='{eid}'>"
                        "<select name='units' style='width:160px;'>"
                        "<option value='abs'>Monto</option>"
                        "<option value='pct_payment'>% del pago</option>"
                        "<option value='pct_target'>% del gasto</option>"
                        "</select> "
                        f"<input type='number' step='0.01' name='value' style='width:120px;' {input_disabled_attr}> "
                        f"<input type='submit' value='Crear' {input_disabled_attr}>"
                        "</form>"
                    )
                    shortcuts_html = (
                        "<div style='margin-top:4px;font-size:12px;opacity:.8;'>Atajos: "
                        f"<a href='#' onclick=\"var f=this.parentNode.previousElementSibling;f.elements['units'].value='abs';"
                        f"f.elements['value'].value='{max_assign_now:.2f}';return false;\">máximo</a> · "
                        f"<a href='#' onclick=\"var f=this.parentNode.previousElementSibling;f.elements['units'].value='pct_target';"
                        f"f.elements['value'].value='100';return false;\">100% del gasto restante</a> · "
                        f"<a href='#' onclick=\"var f=this.parentNode.previousElementSibling;f.elements['units'].value='pct_payment';"
                        f"f.elements['value'].value='100';return false;\">100% del pago</a>"
                        "</div>"
                    )
                    action_cell = f"<td>{form_html}{shortcuts_html}</td>"
                else:
                    action_cell = "<td><span class='button disabled' title='Disponible solo para administradores'>Crear deuda</span></td>"

                body.append(
                    "<tr>"
                    f"<td>{eid}</td>"
                    f"<td>{html.escape((e.get('description') or '') + ' — ' + e['spender_name'])}</td>"
                    f"<td>{format_currency(total_g, currency)}</td>"
                    f"<td>{format_currency(asg, currency)}</td>"
                    f"<td>{format_currency(rec, currency)}</td>"
                    f"<td>{format_currency(owed, currency)}</td>"
                    f"<td>{format_currency(max_assign_now, currency)}</td>"
                    f"{action_cell}"
                    "</tr>"
                )
            body.append("</table>")

        # ------- Deudas de este pago --------
        conn2 = get_db_connection()
        # Todas las deudas de este pago
        debts = conn2.execute(
            "SELECT d.id, d.from_participant_id, d.to_participant_id, d.amount, d.type, d.settled_amount, d.expense_id, "
            "       pf.name AS from_name, pt.name AS to_name "
            "FROM debts d JOIN participants pf ON pf.id = d.from_participant_id "
            "JOIN participants pt ON pt.id = d.to_participant_id "
            "WHERE d.payment_id = ? ORDER BY d.id",
            (payment_id,)
        ).fetchall()

        # Caja disponible del pago para saldar (monto del pago menos todo lo ya saldado desde este pago)
        row_cash = conn2.execute(
            "SELECT COALESCE(SUM(ds.amount),0.0) AS s "
            "FROM debt_settlements ds JOIN debts d ON d.id = ds.debt_id "
            "WHERE d.payment_id = ?",
            (payment_id,)
        ).fetchone()
        total_settled_in_payment = float(row_cash['s'] or 0.0)
        available_cash_for_payment = max(float(pay['amount']) - total_settled_in_payment, 0.0)

        # Traemos los settlements por deuda para poder 'des-saldar'
        debt_ids = [str(d['id']) for d in debts]
        settlements_map: Dict[int, List[Dict[str, Any]]] = {}
        if debt_ids:
            placeholders = ",".join("?" for _ in debt_ids)
            rows_set = conn2.execute(
                f"SELECT id, debt_id, amount, date FROM debt_settlements WHERE debt_id IN ({placeholders}) ORDER BY id DESC",
                tuple(int(x) for x in debt_ids)
            ).fetchall()
            for s in rows_set:
                settlements_map.setdefault(s['debt_id'], []).append(s)
        conn2.close()

        body.append("<h2>Deudas de este pago</h2>")
        if not debts:
            body.append("<p>Este pago aún no tiene deudas asignadas.</p>")
        else:
            eps = 1e-9
            body.append("<table><tr><th>ID</th><th>De</th><th>A</th><th>Concepto</th><th>Monto</th><th>Saldado</th><th>Pendiente</th><th>Acciones</th></tr>")
            for d in debts:
                pending = float(d['amount']) - float(d['settled_amount'] or 0.0)
                label = "gasto #" + str(d['expense_id']) if d['type']=='expense' and d['expense_id'] else "compensación"

                # Acciones por deuda:
                # - Si hay pendiente y hay caja disponible: mostrar form para saldar (POST /debt/settle)
                # - Si está completamente saldada: mostrar "Saldada"
                # - Mostrar botón Eliminar solo si proyecto abierto y sin settlements
                acciones_html = []
                if pending > eps and available_cash_for_payment > eps:
                    if write_access:
                        max_now = min(pending, available_cash_for_payment)
                        email_checkbox = ""
                        if EMAIL_ENABLED:
                            email_checkbox = " <label style='font-size:12px; margin-left: 8px; font-weight: normal;'><input type='checkbox' name='send_email' value='yes'> Notificar</label>"
                        acciones_html.append(
                            "<form method='post' action='/debt/settle' style='margin:0;'>"
                            f"<input type='hidden' name='debt_id' value='{d['id']}'>"
                            f"<input type='number' step='0.01' name='amount' min='0' max='{max_now:.2f}' value='{max_now:.2f}' required>"
                            " <input type='submit' value='Saldar'>"
                            f"{email_checkbox}"
                            "</form>"
                        )
                    else:
                        acciones_html.append("<span class='button disabled' title='Disponible solo para administradores'>Saldar</span>")
                elif pending <= eps:
                    acciones_html.append("<span class='success'>Saldada</span>")
                else:
                    # No hay caja disponible en este pago
                    acciones_html.append("<span class='status-yellow' style='padding:2px 6px;border-radius:4px;display:inline-block;'>Sin caja disponible en este pago</span>")

                # Botón eliminar deuda (solo si abierto y sin settlements)
                if is_open and (d['settled_amount'] or 0.0) <= eps:
                    if write_access:
                        acciones_html.append(
                            f"<a class='button' href='/debt/delete?id={d['id']}' onclick=\"return confirm('¿Eliminar deuda?');\">Eliminar</a>"
                        )
                    else:
                        acciones_html.append("<span class='button disabled' title='Disponible solo para administradores'>Eliminar</span>")

                # Listar settlements (con botón Deshacer)
                s_rows = settlements_map.get(d['id'], [])
                if s_rows:
                    items = []
                    for s in s_rows:
                        if write_access:
                            undo_control = (
                                f"<a class='button' href='/settlement/delete?id={s['id']}' onclick=\"return confirm('¿Estás seguro de que quieres deshacer este saldo?');\">Deshacer</a>"
                            )
                        else:
                            undo_control = "<span class='button disabled' title='Disponible solo para administradores'>Deshacer</span>"
                        items.append(
                            f"<li>{format_currency(float(s['amount']), currency)} — {html.escape(s['date'])} "
                            f"{undo_control}</li>"
                        )
                    acciones_html.append("<div style='margin-top:6px;'><strong>Movimientos:</strong><ul style='margin:6px 0 0 18px;'>" + "".join(items) + "</ul></div>")

                body.append(
                    f"<tr>"
                    f"<td>{d['id']}</td>"
                    f"<td>{html.escape(d['from_name'])}</td>"
                    f"<td>{html.escape(d['to_name'])}</td>"
                    f"<td>{html.escape(label)}</td>"
                    f"<td>{format_currency(float(d['amount']), currency)}</td>"
                    f"<td>{format_currency(float(d['settled_amount'] or 0.0), currency)}</td>"
                    f"<td>{format_currency(max(pending, 0.0), currency)}</td>"
                    f"<td>{''.join(acciones_html) if acciones_html else '-'}</td>"
                    f"</tr>"
                )
            body.append("</table>")


        body.append(f"<p><a class='button' href='/project?id={project_id}'>Volver al proyecto</a></p>")
        self.respond('Deudas del pago (manual)', '\n'.join(body))


    def handle_create_debt_participant_post(self, data):
        """
        Crea una deuda de compensación (type='comp') desde un pago hacia un participante.
        Valida:
        - proyecto abierto
        - monto > 0
        - no exceder disponible del pago
        - no exceder disponible del participante (proyectado - asignado)
        - unidades: abs | pct_payment | pct_projected
        En error: 303 a /payment/debts?payment_id=...&error=...
        En éxito: 303 a /payment/debts?payment_id=...
        """
        import urllib.parse as _u

        def _redirect(payment_id: int, msg: str = None):
            self.send_response(303)
            if msg:
                self.send_header('Location', f"/payment/debts?payment_id={payment_id}&error={_u.quote_plus(msg)}")
            else:
                self.send_header('Location', f"/payment/debts?payment_id={payment_id}")
            self.end_headers()

        try:
            payment_id = int(data.get('payment_id'))
            project_id = int(data.get('project_id'))
            to_participant_id = int(data.get('participant_id'))
            units = (data.get('units') or 'abs').strip()
            value_raw = (data.get('value') or '').strip()
            value = float(value_raw) if value_raw != '' else 0.0
        except Exception:
            # Datos faltantes o inválidos
            return _redirect(payment_id if 'payment_id' in data else 0, "Datos inválidos en el formulario.")

        conn = get_db_connection()
        try:
            # Pago + proyecto + receptor
            pay = conn.execute(
                "SELECT p.*, proj.currency, proj.name as project_name, proj.total_amount, proj.status as project_status, "
                "       p.receiver_id "
                "FROM payments p "
                "JOIN projects proj ON p.project_id = proj.id "
                "WHERE p.id = ?",
                (payment_id,)
            ).fetchone()
            if not pay:
                conn.close()
                self.send_error(404, 'Pago no encontrado')
                return
            if pay['project_id'] != project_id:
                conn.close()
                self.send_error(400, 'Proyecto inválido para este pago')
                return

            is_open = (pay['project_status'] in ('open_collecting', 'open_ready'))
            if not is_open:
                conn.close()
                return _redirect(payment_id, "El proyecto está cerrado: no se pueden crear deudas.")

            # Disponible del PAGO (independiente de si saldaste o no)
            already_assigned_this_payment = conn.execute(
                "SELECT COALESCE(SUM(amount),0.0) AS t FROM debts WHERE payment_id = ?",
                (payment_id,)
            ).fetchone()['t'] or 0.0
            payment_left = max(pay['amount'] - already_assigned_this_payment, 0.0)

            # ---- Proyectado de ESTA persona (mismo cálculo que en la vista) ----
            # Traemos su pp + todos para calcular pools
            pp_rows = conn.execute(
                "SELECT pp.id AS pp_id, pp.participant_id, pp.fixed_type, pp.fixed_value, pp.variable_type, pp.variable_value "
                "FROM project_participants pp "
                "WHERE pp.project_id = ? AND pp.removed = 0",
                (project_id,)
            ).fetchall()

            # Gastos totales
            total_expenses_sum = conn.execute(
                "SELECT COALESCE(SUM(amount),0.0) AS t FROM expenses WHERE project_id = ?",
                (project_id,)
            ).fetchone()['t'] or 0.0

            total_amount = pay['total_amount']
            total_fixed_all = 0.0
            for pp in pp_rows:
                if pp['fixed_type'] == 'fixed':
                    total_fixed_all += pp['fixed_value']
                elif pp['fixed_type'] == 'absolute_percentage':
                    total_fixed_all += total_amount * (pp['fixed_value'] / 100.0)

            variable_pool = max(total_amount - total_fixed_all - total_expenses_sum, 0.0)
            var_sum = 0.0
            num_eq = 0
            for pp in pp_rows:
                if pp['variable_type'] == 'variable_percentage':
                    var_sum += (pp['variable_value'] / 100.0) * variable_pool
                elif pp['variable_type'] == 'equitable_share':
                    num_eq += 1
            equitable_each = (max(variable_pool - var_sum, 0.0) / num_eq) if num_eq > 0 else 0.0

            def _projected_for_pid(pid: int) -> float:
                fixed = 0.0
                var = 0.0
                for pp in pp_rows:
                    if pp['participant_id'] != pid:
                        continue
                    if pp['fixed_type'] == 'fixed':
                        fixed = pp['fixed_value']
                    elif pp['fixed_type'] == 'absolute_percentage':
                        fixed = total_amount * (pp['fixed_value'] / 100.0)

                    if pp['variable_type'] == 'variable_percentage':
                        var = (pp['variable_value'] / 100.0) * variable_pool
                    elif pp['variable_type'] == 'equitable_share':
                        var = equitable_each
                    break
                return max(fixed + var, 0.0)

            projected_target = _projected_for_pid(to_participant_id)

            # Asignado global a esta persona (sólo compensación)
            assigned_target = conn.execute(
                "SELECT COALESCE(SUM(amount),0.0) AS a "
                "FROM debts WHERE project_id = ? AND type = 'comp' AND to_participant_id = ?",
                (project_id, to_participant_id)
            ).fetchone()['a'] or 0.0

            remaining_for_person = max(projected_target - assigned_target, 0.0)

            # ---- Convertir units -> monto solicitado ----
            if units == 'abs':
                desired = value
            elif units == 'pct_payment':
                desired = pay['amount'] * (value / 100.0)
            elif units == 'pct_projected':
                desired = projected_target * (value / 100.0)
            else:
                conn.close()
                return _redirect(payment_id, "Unidades inválidas.")

            # Validaciones duras (no auto-recortar)
            if desired <= 0.0:
                conn.close()
                return _redirect(payment_id, "El monto debe ser mayor que cero.")

            max_assign_now = min(payment_left, remaining_for_person)
            if max_assign_now <= 0.0:
                conn.close()
                return _redirect(payment_id, "No hay monto disponible para asignar (pago o participante sin margen).")

            if desired - max_assign_now > 1e-9:
                # Excede; mostrar mensaje claro
                msg = (f"El monto excede el máximo permitidos para esta persona. "
                    f"Máximo posible ahora: {max_assign_now:.2f}")
                conn.close()
                return _redirect(payment_id, msg)

            # Insertar deuda (type='comp'), sin saldar
            conn.execute(
                "INSERT INTO debts (project_id, payment_id, from_participant_id, to_participant_id, expense_id, type, amount, settled_amount) "
                "VALUES (?, ?, ?, ?, NULL, 'comp', ?, 0.0)",
                (project_id, payment_id, pay['receiver_id'], to_participant_id, desired)
            )
            conn.commit()
            conn.close()
            return _redirect(payment_id)

        except Exception as e:
            try:
                conn.rollback()
                conn.close()
            except Exception:
                pass
            # Redirigir con error genérico
            self.send_response(303)
            self.send_header('Location', f"/payment/debts?payment_id={payment_id}&error=Error%20inesperado%20al%20crear%20la%20deuda")
            self.end_headers()

    def handle_create_debt_expense_post(self, data: Dict[str, Any]) -> None:
        """Crea una deuda tipo 'expense' desde un pago. Valida y rechaza si se exceden máximos."""
        from urllib.parse import quote_plus

        def redirect_error(payment_id: int, msg: str) -> None:
            self.redirect(f"/payment/debts?payment_id={payment_id}&error={quote_plus(msg)}")

        # --- params obligatorios ---
        try:
            payment_id = int(data.get('payment_id'))
            project_id = int(data.get('project_id'))
            # aceptar ambos nombres por compatibilidad
            expense_id = int(data.get('expense_id') or data.get('eid'))
            units = (data.get('units') or '').strip()
            value = float(data.get('value'))
        except Exception:
            # si algo viene mal formado
            try:
                p = int(data.get('payment_id') or 0)
            except Exception:
                p = 0
            return redirect_error(p, "Parámetros inválidos.")

        # --- cargar pago + proyecto ---
        conn = get_db_connection()
        pay = conn.execute(
            "SELECT p.*, pr.currency, pr.status AS project_status "
            "FROM payments p JOIN projects pr ON pr.id = p.project_id WHERE p.id = ?",
            (payment_id,)
        ).fetchone()
        if not pay:
            conn.close()
            return self.send_error(404, "Pago no encontrado")

        if pay['project_id'] != project_id:
            conn.close()
            return redirect_error(payment_id, "El gasto no pertenece a este proyecto.")

        # proyecto cerrado: no crear
        if pay['project_status'] not in ('open_collecting', 'open_ready'):
            conn.close()
            return redirect_error(payment_id, "El proyecto está cerrado: no se pueden crear deudas.")

        # --- cargar gasto ---
        exp = conn.execute(
            "SELECT id, amount, participant_id AS spender_id FROM expenses "
            "WHERE id = ? AND project_id = ?",
            (expense_id, project_id)
        ).fetchone()
        if not exp:
            conn.close()
            return redirect_error(payment_id, "Gasto no encontrado.")

        # --- disponible del pago ---
        already_assigned_this_payment = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS t FROM debts WHERE payment_id = ?",
            (payment_id,)
        ).fetchone()['t'] or 0.0
        payment_left = max((pay['amount'] or 0.0) - already_assigned_this_payment, 0.0)

        # --- disponible del gasto (resta todo lo ya asignado a este gasto, sin importar pago) ---
        already_assigned_to_expense = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS t FROM debts "
            "WHERE project_id = ? AND type = 'expense' AND expense_id = ?",
            (project_id, expense_id)
        ).fetchone()['t'] or 0.0
        remaining_for_expense = max((exp['amount'] or 0.0) - already_assigned_to_expense, 0.0)

        # --- máximo asignable ahora ---
        max_assign_now = min(payment_left, remaining_for_expense)

        # --- convertir unidades a monto ---
        units_norm = units.lower()
        amount = 0.0
        if units_norm in ('abs', 'amount', 'monto'):
            amount = value
        elif units_norm in ('pct_payment', '%_payment', '%pago'):
            amount = (pay['amount'] or 0.0) * (value / 100.0)
        elif units_norm in ('pct_target', 'pct_expense', '%_gasto', '%gasto'):  # aceptar ambos nombres
            amount = (exp['amount'] or 0.0) * (value / 100.0)
        else:
            conn.close()
            return redirect_error(payment_id, "Unidades inválidas.")

        # --- validaciones duras: no recortar, rechazar ---
        eps = 1e-9
        if amount <= eps:
            conn.close()
            return redirect_error(payment_id, "El monto debe ser mayor que cero.")
        if max_assign_now <= eps:
            conn.close()
            return redirect_error(payment_id, "No hay saldo disponible para este gasto o este pago.")
        if amount > max_assign_now + eps:
            conn.close()
            return redirect_error(
                payment_id,
                f"El monto excede el máximo permitido para este gasto. Máximo posible ahora: {max_assign_now:.2f}"
            )

        # --- insertar deuda ---
        conn.execute(
            "INSERT INTO debts (project_id, payment_id, type, from_participant_id, to_participant_id, "
            " amount, settled_amount, expense_id) "
            "VALUES (?, ?, 'expense', ?, ?, ?, 0.0, ?)",
            (
                project_id,
                payment_id,
                pay['receiver_id'],           # quien recibió el pago -> paga
                exp['spender_id'],            # quien hizo el gasto -> cobra
                float(amount),
                expense_id
            )
        )
        conn.commit()
        conn.close()

        # volver a la pantalla del pago
        self.redirect(f"/payment/debts?payment_id={payment_id}")


    def handle_delete_debt(self, debt_id: int) -> None:
        """Elimina una deuda si no tiene settlements y el proyecto está abierto."""
        conn = get_db_connection()
        d = conn.execute(
            "SELECT d.id, d.project_id, d.payment_id, d.type, pr.is_open FROM debts d JOIN projects pr ON pr.id = d.project_id WHERE d.id = ?",
            (debt_id,)
        ).fetchone()
        if not d:
            conn.close()
            self.send_error(404, 'Deuda no encontrada')
            return
        if d['is_open'] == 0 and d['type'] != 'personal':
            conn.close()
            self.send_error(400, 'El proyecto está cerrado: no se pueden borrar deudas')
            return
        has_settlements = conn.execute("SELECT COUNT(*) AS c FROM debt_settlements WHERE debt_id = ?", (debt_id,)).fetchone()['c'] > 0
        if has_settlements:
            conn.close()
            self.send_error(400, 'No se puede eliminar la deuda porque ya tiene saldos registrados')
            return
        with conn:
            conn.execute("DELETE FROM debts WHERE id = ?", (debt_id,))
        pid = d['payment_id']
        prj = d['project_id']
        debt_type = d['type']
        conn.close()
        self.update_project_status(prj)
        if pid:
            self.redirect(f"/payment/debts?payment_id={pid}")
        elif debt_type == 'personal':
            self.redirect(f"/project/personal_debts?project_id={prj}")
        else:
            self.redirect(f"/project?id={prj}")



    def handle_simplified_debts(self, project_id: int) -> None:
        """Vista paralela: agrupa deudas (pendientes) por par De->A, sin tocar las deudas originales."""
        conn = get_db_connection()
        pr = conn.execute("SELECT name, currency, status FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return

        if pr.get('status') != 'closed_settle':
            conn.close()
            self.handle_project_view(project_id, 'La simplificación sólo está disponible en "Cerrado - listo para saldar".')
            return

        # Agrupar pendientes por par (from -> to), sumando TODO tipo de deudas y TODO pago
        rows = conn.execute(
            "SELECT d.from_participant_id AS from_id, d.to_participant_id AS to_id, "
            "       SUM(d.amount - d.settled_amount) AS pending "
            "FROM debts d "
            "WHERE d.project_id = ? AND d.amount > d.settled_amount AND d.type != 'personal'"
            "GROUP BY d.from_participant_id, d.to_participant_id "
            "HAVING SUM(d.amount - d.settled_amount) > 1e-9 "
            "ORDER BY from_id, to_id",
            (project_id,)
        ).fetchall()

        # Nombres
        names = {r['id']: r['name'] for r in conn.execute("SELECT id, name FROM participants").fetchall()}
        conn.close()

        body_parts = []
        body_parts.append(f"<h1>Deudas simplificadas — {html.escape(pr['name'])}</h1>")
        body_parts.append("<p>Esta vista no modifica las deudas originales por pago. Al saldar aquí, se saldan automáticamente las deudas subyacentes correspondientes.</p>")

        if not rows:
            body_parts.append("<p>No hay deudas pendientes.</p>")
            body_parts.append(f"<p><a class='button' href='/project?id={project_id}'>Volver</a></p>")
            self.respond('Deudas simplificadas', '\n'.join(body_parts))
            return

        body_parts.append('<table><tr><th>De</th><th>A</th><th>Pendiente</th><th>Acción</th></tr>')
        for r in rows:
            pending = r['pending'] or 0.0
            from_name = names.get(r['from_id'], f"ID {r['from_id']}")
            to_name = names.get(r['to_id'], f"ID {r['to_id']}")
            form = (
                f"<form method='post' action='/simplified/settle' style='margin:0;'>"
                f"<input type='hidden' name='project_id' value='{project_id}'>"
                f"<input type='hidden' name='from_id' value='{r['from_id']}'>"
                f"<input type='hidden' name='to_id' value='{r['to_id']}'>"
                f"<input type='number' step='0.01' name='amount' min='0' max='{pending:.2f}' value='{pending:.2f}' required>"
                f"<input type='submit' value='Saldar simplificada'>"
                f"</form>"
            )
            body_parts.append(
                f"<tr class='status-yellow'><td>{html.escape(from_name)}</td>"
                f"<td>{html.escape(to_name)}</td>"
                f"<td>{format_currency(pending, pr['currency'])}</td>"
                f"<td>{form}</td></tr>"
            )
        body_parts.append('</table>')
        body_parts.append(f"<p><a class='button' href='/project?id={project_id}'>Volver</a></p>")
        self.respond('Deudas simplificadas', '\n'.join(body_parts))

    def handle_simplified_settle_post(self, data: Dict[str, Any]) -> None:
        """Liquida una 'deuda simplificada' aplicando saldos sobre las deudas originales en orden.
        No crea nuevas deudas; sólo genera debt_settlements sobre las existentes.
        Respeta el cash disponible por pago.
        """
        try:
            project_id = int(data.get('project_id'))
            from_id = int(data.get('from_id'))
            to_id = int(data.get('to_id'))
            amount = float(data.get('amount', '0') or 0)
        except Exception:
            self.send_error(400, 'Parámetros inválidos')
            return
        if amount <= 0:
            self.send_error(400, 'Monto inválido')
            return

        conn = get_db_connection()
        pr = conn.execute("SELECT status FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            self.send_error(404, 'Proyecto no encontrado')
            return
        if pr.get('status') not in ('closed_settle', 'finished'):
            conn.close()
            self.handle_project_view(project_id, 'La simplificación sólo se puede saldar en "Cerrado - listo para saldar".')
            return

        # Traer deudas pendientes del par from->to, ordenadas por prioridad y antigüedad
        debts = conn.execute(
            "SELECT id, payment_id, amount, settled_amount, type "
            "FROM debts "
            "WHERE project_id = ? AND from_participant_id = ? AND to_participant_id = ? AND amount > settled_amount "
            "ORDER BY CASE type WHEN 'expense' THEN 1 WHEN 'fixed' THEN 2 WHEN 'variable' THEN 3 WHEN 'equitable' THEN 4 ELSE 5 END, id",
            (project_id, from_id, to_id)
        ).fetchall()
        if not debts:
            conn.close()
            self.redirect(f"/project/simplified?id={project_id}")
            return

        # Cash disponible por pago (margen restante para salir de ese pago)
        pay_avail_rows = conn.execute(
            "SELECT p.id AS payment_id, (p.amount - COALESCE(SUM(d.settled_amount),0.0)) AS available "
            "FROM payments p LEFT JOIN debts d ON d.payment_id = p.id "
            "WHERE p.project_id = ? GROUP BY p.id",
            (project_id,)
        ).fetchall()
        avail = {r['payment_id']: (r['available'] or 0.0) for r in pay_avail_rows}

        remaining = amount
        today = datetime.date.today().isoformat()

        with conn:
            for d in debts:
                if remaining <= 1e-9:
                    break
                pending = (d['amount'] - d['settled_amount'])
                if pending <= 1e-9:
                    continue
                pid = d['payment_id']
                pay_left = max(avail.get(pid, 0.0), 0.0)
                if pay_left <= 1e-9:
                    continue
                apply_amt = min(pending, remaining, pay_left)
                if apply_amt <= 1e-9:
                    continue
                # Aplicar el saldo a la deuda original
                conn.execute("UPDATE debts SET settled_amount = settled_amount + ? WHERE id = ?", (apply_amt, d['id']))
                conn.execute("INSERT INTO debt_settlements (debt_id, amount, date) VALUES (?, ?, ?)", (d['id'], apply_amt, today))
                # Actualizar contadores
                remaining -= apply_amt
                avail[pid] = pay_left - apply_amt

        conn.close()
        # Actualiza estado (puede pasar a 'finished')
        self.update_project_status(project_id)
        self.redirect(f"/project/simplified?id={project_id}")

    def handle_settle_debt_post(self, data: Dict[str, Any]) -> None:
        """Saldar una deuda. Para 'personal' no se verifica cash por pago y se redirige a la vista de personales."""
        debt_id = int(data.get('debt_id'))
        try:
            amount = float(data.get('amount', '0') or 0)
        except Exception:
            amount = 0.0
        
        # Verificar si se debe enviar email
        send_email = data.get('send_email') == 'yes'
        
        conn = get_db_connection()
        debt = conn.execute("SELECT * FROM debts WHERE id = ?", (debt_id,)).fetchone()
        if not debt:
            conn.close()
            self.send_error(404, 'Deuda no encontrada')
            return
        pending = debt['amount'] - debt['settled_amount']
        if amount <= 0 or amount > pending + 1e-9:
            conn.close()
            self.send_error(400, 'Monto inválido para saldar')
            return

        project_id = debt['project_id']
        debt_type = debt['type']

        # Caso especial: deudas personales no consumen "caja" de ningún pago
        if debt_type == 'personal':
            with conn:
                conn.execute("UPDATE debts SET settled_amount = settled_amount + ? WHERE id = ?", (amount, debt_id))
                conn.execute("INSERT INTO debt_settlements (debt_id, amount, date) VALUES (?, ?, ?)",
                            (debt_id, amount, datetime.date.today().isoformat()))
            
            # Enviar email si se solicitó
            email_status = ""
            if send_email and EMAIL_ENABLED:
                project = conn.execute("SELECT name, currency FROM projects WHERE id = ?", (project_id,)).fetchone()
                from_p = conn.execute("SELECT * FROM participants WHERE id = ?", (debt['from_participant_id'],)).fetchone()
                to_p = conn.execute("SELECT * FROM participants WHERE id = ?", (debt['to_participant_id'],)).fetchone()
                success, msg = send_debt_settlement_email(from_p, to_p, amount, project['currency'], project['name'])
                if success and msg:
                    email_status = f"&email_sent=yes&email_msg={urllib.parse.quote(msg)}"
                elif not success:
                    email_status = f"&email_sent=no&email_msg={urllib.parse.quote(msg)}"
            
            conn.close()
            self.update_project_status(project_id)  # status ignora 'personal'
            self.redirect(f"/project/personal_debts?project_id={project_id}{email_status}")
            return        # Deudas normales: validar cash disponible por pago
        
        payment = conn.execute("SELECT amount FROM payments WHERE id = ?", (debt['payment_id'],)).fetchone()
        if not payment:
            conn.close()
            self.send_error(404, 'Pago asociado no encontrado')
            return
        total_settled_for_payment = conn.execute(
            "SELECT COALESCE(SUM(settled_amount),0.0) AS total FROM debts WHERE payment_id = ?",
            (debt['payment_id'],)
        ).fetchone()['total']
        available_cash = payment['amount'] - total_settled_for_payment
        if amount > available_cash + 1e-9:
            conn.close()
            self.send_error(400, 'No hay suficiente dinero en el pago para saldar esta cantidad')
            return

        with conn:
            conn.execute("UPDATE debts SET settled_amount = settled_amount + ? WHERE id = ?", (amount, debt_id))
            conn.execute("INSERT INTO debt_settlements (debt_id, amount, date) VALUES (?, ?, ?)",
                        (debt_id, amount, datetime.date.today().isoformat()))
        
        # Enviar email si se solicitó
        email_status = ""
        if send_email and EMAIL_ENABLED:
            project = conn.execute("SELECT name, currency FROM projects WHERE id = ?", (project_id,)).fetchone()
            from_p = conn.execute("SELECT * FROM participants WHERE id = ?", (debt['from_participant_id'],)).fetchone()
            to_p = conn.execute("SELECT * FROM participants WHERE id = ?", (debt['to_participant_id'],)).fetchone()
            success, msg = send_debt_settlement_email(from_p, to_p, amount, project['currency'], project['name'])
            if success and msg:
                email_status = f"&email_sent=yes&email_msg={urllib.parse.quote(msg)}"
            elif not success:
                email_status = f"&email_sent=no&email_msg={urllib.parse.quote(msg)}"
        
        conn.close()
        self.update_project_status(project_id)
        self.redirect(f'/payment/debts?payment_id={debt["payment_id"]}{email_status}')


    def handle_participant_view(self, participant_id: int) -> None:
        """Vista detallada de un participante con todos sus movimientos e información."""
        conn = get_db_connection()
        
        # Datos personales del participante
        participant = conn.execute(
            "SELECT * FROM participants WHERE id = ?",
            (participant_id,)
        ).fetchone()
        
        if not participant:
            conn.close()
            self.send_error(404, 'Participante no encontrado')
            return
        
        # === TOTALES GENERALES ===
        # Total ganado (settlements recibidos, excluyendo expense)
        settlements_received = conn.execute(
            "SELECT pr.currency, COALESCE(SUM(ds.amount), 0.0) AS total "
            "FROM debt_settlements ds "
            "JOIN debts d ON ds.debt_id = d.id "
            "JOIN projects pr ON d.project_id = pr.id "
            "WHERE d.to_participant_id = ? AND d.type != 'expense' "
            "GROUP BY pr.currency",
            (participant_id,)
        ).fetchall()
        
        # Ajuste por deudas personales (sumas y restas)
        personal_delta = conn.execute(
            "SELECT pr.currency, "
            "       COALESCE(SUM(CASE WHEN d.to_participant_id = ? THEN ds.amount ELSE 0 END), 0.0) - "
            "       COALESCE(SUM(CASE WHEN d.from_participant_id = ? THEN ds.amount ELSE 0 END), 0.0) AS delta "
            "FROM debt_settlements ds "
            "JOIN debts d ON ds.debt_id = d.id "
            "JOIN projects pr ON d.project_id = pr.id "
            "WHERE d.type = 'personal' AND (d.to_participant_id = ? OR d.from_participant_id = ?) "
            "GROUP BY pr.currency",
            (participant_id, participant_id, participant_id, participant_id)
        ).fetchall()
        
        # Consolidar totales ganados
        total_ganado = {}
        for row in settlements_received:
            total_ganado[row['currency']] = row['total']
        for row in personal_delta:
            total_ganado[row['currency']] = total_ganado.get(row['currency'], 0.0) + row['delta']
        
        # Total adeudado hacia él (deudas pendientes donde él es to_participant)
        owed_to_him = conn.execute(
            "SELECT pr.currency, COALESCE(SUM(d.amount - d.settled_amount), 0.0) AS total "
            "FROM debts d "
            "JOIN projects pr ON d.project_id = pr.id "
            "WHERE d.to_participant_id = ? AND d.amount > d.settled_amount "
            "GROUP BY pr.currency",
            (participant_id,)
        ).fetchall()
        
        # Total que él debe a otros (deudas pendientes donde él es from_participant)
        he_owes = conn.execute(
            "SELECT pr.currency, COALESCE(SUM(d.amount - d.settled_amount), 0.0) AS total "
            "FROM debts d "
            "JOIN projects pr ON d.project_id = pr.id "
            "WHERE d.from_participant_id = ? AND d.amount > d.settled_amount "
            "GROUP BY pr.currency",
            (participant_id,)
        ).fetchall()
        
        # Total de gastos efectuados por él
        total_expenses = conn.execute(
            "SELECT pr.currency, COALESCE(SUM(e.amount), 0.0) AS total "
            "FROM expenses e "
            "JOIN projects pr ON e.project_id = pr.id "
            "WHERE e.participant_id = ? "
            "GROUP BY pr.currency",
            (participant_id,)
        ).fetchall()
        
        # Total recibido en pagos a su nombre
        total_payments = conn.execute(
            "SELECT pr.currency, COALESCE(SUM(p.amount), 0.0) AS total "
            "FROM payments p "
            "JOIN projects pr ON p.project_id = pr.id "
            "WHERE p.receiver_id = ? "
            "GROUP BY pr.currency",
            (participant_id,)
        ).fetchall()
        
        # === DEUDAS PENDIENTES QUE DEBE PAGAR (orden: USD primero, ARS después, mayor a menor) ===
        pending_debts_he_owes_raw = conn.execute(
            "SELECT d.id, d.amount, d.settled_amount, pr.name AS project_name, pr.currency, "
            "       pt.name AS to_name, pt.alias AS to_alias, p.id AS payment_id, d.type "
            "FROM debts d "
            "JOIN projects pr ON d.project_id = pr.id "
            "JOIN participants pt ON d.to_participant_id = pt.id "
            "LEFT JOIN payments p ON d.payment_id = p.id "
            "WHERE d.from_participant_id = ? AND d.amount > d.settled_amount "
            "ORDER BY CASE pr.currency WHEN 'USD' THEN 1 WHEN 'ARS' THEN 2 ELSE 3 END, (d.amount - d.settled_amount) DESC",
            (participant_id,)
        ).fetchall()
        
        # Filtrar deudas con pendiente > epsilon
        eps = 1e-6
        pending_debts_he_owes = [d for d in pending_debts_he_owes_raw if (d['amount'] - d['settled_amount']) > eps]
        
        # === DEUDAS PENDIENTES HACIA ÉL (orden: USD primero, ARS después, mayor a menor) ===
        pending_debts_owed_to_him_raw = conn.execute(
            "SELECT d.id, d.amount, d.settled_amount, pr.name AS project_name, pr.currency, "
            "       pf.name AS from_name, p.id AS payment_id, d.type "
            "FROM debts d "
            "JOIN projects pr ON d.project_id = pr.id "
            "JOIN participants pf ON d.from_participant_id = pf.id "
            "LEFT JOIN payments p ON d.payment_id = p.id "
            "WHERE d.to_participant_id = ? AND d.amount > d.settled_amount "
            "ORDER BY CASE pr.currency WHEN 'USD' THEN 1 WHEN 'ARS' THEN 2 ELSE 3 END, (d.amount - d.settled_amount) DESC",
            (participant_id,)
        ).fetchall()
        
        # Filtrar deudas con pendiente > epsilon
        pending_debts_owed_to_him = [d for d in pending_debts_owed_to_him_raw if (d['amount'] - d['settled_amount']) > eps]
        
        # === HISTORIAL DE MONTOS RECIBIDOS (ordenado por fecha, más recientes primero) ===
        received_history = conn.execute(
            "SELECT ds.amount, ds.date, pr.name AS project_name, pr.currency, "
            "       pf.name AS from_name, p.id AS payment_id, d.type "
            "FROM debt_settlements ds "
            "JOIN debts d ON ds.debt_id = d.id "
            "JOIN projects pr ON d.project_id = pr.id "
            "JOIN participants pf ON d.from_participant_id = pf.id "
            "LEFT JOIN payments p ON d.payment_id = p.id "
            "WHERE d.to_participant_id = ? "
            "ORDER BY ds.date DESC, ds.id DESC",
            (participant_id,)
        ).fetchall()
        
        # === HISTORIAL DE MONTOS PAGADOS (ordenado por fecha, más recientes primero) ===
        paid_history = conn.execute(
            "SELECT ds.amount, ds.date, pr.name AS project_name, pr.currency, "
            "       pt.name AS to_name, p.id AS payment_id, d.type "
            "FROM debt_settlements ds "
            "JOIN debts d ON ds.debt_id = d.id "
            "JOIN projects pr ON d.project_id = pr.id "
            "JOIN participants pt ON d.to_participant_id = pt.id "
            "LEFT JOIN payments p ON d.payment_id = p.id "
            "WHERE d.from_participant_id = ? "
            "ORDER BY ds.date DESC, ds.id DESC",
            (participant_id,)
        ).fetchall()
        
        conn.close()
        
        # === CONSTRUIR HTML ===
        body_parts = []
        body_parts.append(f"<h1>{html.escape(participant['name'])}</h1>")
        
        # Datos personales
        body_parts.append("<h2>Datos personales</h2>")
        body_parts.append("<table>")
        body_parts.append(f"<tr><th>Email</th><td>{html.escape(participant.get('email') or '—')}</td></tr>")
        body_parts.append(f"<tr><th>DNI</th><td>{html.escape(participant.get('dni') or '—')}</td></tr>")
        body_parts.append(f"<tr><th>CUIL</th><td>{html.escape(participant.get('cuil') or '—')}</td></tr>")
        body_parts.append(f"<tr><th>Teléfono</th><td>{html.escape(participant.get('phone') or '—')}</td></tr>")
        body_parts.append(f"<tr><th>Alias</th><td>{html.escape(participant.get('alias') or '—')}</td></tr>")
        body_parts.append("</table>")
        
        # Totales generales
        body_parts.append("<h2>Resumen financiero</h2>")
        body_parts.append("<table>")
        body_parts.append("<tr><th>Concepto</th><th>USD</th><th>ARS</th></tr>")
        
        def get_amount(rows, currency):
            for r in rows:
                if r['currency'] == currency:
                    return r['total']
            return 0.0
        
        body_parts.append(
            f"<tr><td><strong>Total ganado</strong></td>"
            f"<td>{format_currency(total_ganado.get('USD', 0.0), 'USD')}</td>"
            f"<td>{format_currency(total_ganado.get('ARS', 0.0), 'ARS')}</td></tr>"
        )
        
        body_parts.append(
            f"<tr><td><strong>Total adeudado</strong></td>"
            f"<td>{format_currency(get_amount(owed_to_him, 'USD'), 'USD')}</td>"
            f"<td>{format_currency(get_amount(owed_to_him, 'ARS'), 'ARS')}</td></tr>"
        )
        
        body_parts.append(
            f"<tr><td><strong>Total que debe a otros</strong></td>"
            f"<td>{format_currency(get_amount(he_owes, 'USD'), 'USD')}</td>"
            f"<td>{format_currency(get_amount(he_owes, 'ARS'), 'ARS')}</td></tr>"
        )
        
        body_parts.append(
            f"<tr><td><strong>Total de gastos efectuados</strong></td>"
            f"<td>{format_currency(get_amount(total_expenses, 'USD'), 'USD')}</td>"
            f"<td>{format_currency(get_amount(total_expenses, 'ARS'), 'ARS')}</td></tr>"
        )
        
        body_parts.append(
            f"<tr><td><strong>Total recibido en pagos</strong></td>"
            f"<td>{format_currency(get_amount(total_payments, 'USD'), 'USD')}</td>"
            f"<td>{format_currency(get_amount(total_payments, 'ARS'), 'ARS')}</td></tr>"
        )
        
        body_parts.append("</table>")
        
        # Deudas pendientes que debe pagar (arriba de todo después de datos personales)
        body_parts.append("<h2>Deudas pendientes que debe pagar</h2>")
        if not pending_debts_he_owes:
            body_parts.append("<p>No tiene deudas pendientes.</p>")
        else:
            body_parts.append("<table>")
            body_parts.append("<tr><th>Proyecto</th><th>A</th><th>Alias</th><th>Monto</th><th>Saldado</th><th>Pendiente</th><th>Moneda</th><th>Concepto</th></tr>")
            for debt in pending_debts_he_owes:
                pending = debt['amount'] - debt['settled_amount']
                concepto = {
                    'comp': 'Compensación',
                    'fixed': 'Fijo',
                    'variable': 'Variable',
                    'equitable': 'Equitativo',
                    'expense': 'Gasto',
                    'personal': 'Personal'
                }.get(debt['type'], debt['type'])

                project_cell = f"<a href='/payment/debts?payment_id={debt['payment_id']}'>{html.escape(debt['project_name'])}</a>" if debt.get('payment_id') else html.escape(debt['project_name'])
                
                body_parts.append(
                    f"<tr>"
                    f"<td>{project_cell}</td>"
                    f"<td>{html.escape(debt['to_name'])}</td>"
                    f"<td>{html.escape(debt.get('to_alias') or '—')}</td>"
                    f"<td>{format_currency(debt['amount'], debt['currency'])}</td>"
                    f"<td>{format_currency(debt['settled_amount'], debt['currency'])}</td>"
                    f"<td>{format_currency(pending, debt['currency'])}</td>"
                    f"<td>{html.escape(debt['currency'])}</td>"
                    f"<td>{html.escape(concepto)}</td>"
                    f"</tr>"
                )
            body_parts.append("</table>")
        
        # Deudas pendientes hacia él
        body_parts.append("<h2>Deudas pendientes</h2>")
        if not pending_debts_owed_to_him:
            body_parts.append("<p>No hay deudas pendientes.</p>")
        else:
            body_parts.append("<table>")
            body_parts.append("<tr><th>Proyecto</th><th>De</th><th>Monto</th><th>Saldado</th><th>Pendiente</th><th>Moneda</th><th>Concepto</th></tr>")
            for debt in pending_debts_owed_to_him:
                pending = debt['amount'] - debt['settled_amount']
                concepto = {
                    'comp': 'Compensación',
                    'fixed': 'Fijo',
                    'variable': 'Variable',
                    'equitable': 'Equitativo',
                    'expense': 'Gasto',
                    'personal': 'Personal'
                }.get(debt['type'], debt['type'])
                
                project_cell = f"<a href='/payment/debts?payment_id={debt['payment_id']}'>{html.escape(debt['project_name'])}</a>" if debt.get('payment_id') else html.escape(debt['project_name'])
                
                body_parts.append(
                    f"<tr>"
                    f"<td>{project_cell}</td>"
                    f"<td>{html.escape(debt['from_name'])}</td>"
                    f"<td>{format_currency(debt['amount'], debt['currency'])}</td>"
                    f"<td>{format_currency(debt['settled_amount'], debt['currency'])}</td>"
                    f"<td>{format_currency(pending, debt['currency'])}</td>"
                    f"<td>{html.escape(debt['currency'])}</td>"
                    f"<td>{html.escape(concepto)}</td>"
                    f"</tr>"
                )
            body_parts.append("</table>")
        
        # Historial de montos recibidos
        body_parts.append("<h2>Historial de montos recibidos</h2>")
        if not received_history:
            body_parts.append("<p>No hay montos recibidos registrados.</p>")
        else:
            body_parts.append("<table>")
            body_parts.append("<tr><th>Fecha</th><th>Proyecto</th><th>De</th><th>Pago #</th><th>Monto</th><th>Moneda</th><th>Concepto</th></tr>")
            for item in received_history:
                concepto = {
                    'comp': 'Compensación',
                    'fixed': 'Fijo',
                    'variable': 'Variable',
                    'equitable': 'Equitativo',
                    'expense': 'Reembolso gasto',
                    'personal': 'Personal'
                }.get(item['type'], item['type'])
                
                payment_link = f"<a href='/payment/debts?payment_id={item['payment_id']}'>#{item['payment_id']}</a>" if item['payment_id'] else "—"
                
                body_parts.append(
                    f"<tr>"
                    f"<td>{html.escape(item['date'])}</td>"
                    f"<td>{html.escape(item['project_name'])}</td>"
                    f"<td>{html.escape(item['from_name'])}</td>"
                    f"<td>{payment_link}</td>"
                    f"<td>{format_currency(item['amount'], item['currency'])}</td>"
                    f"<td>{html.escape(item['currency'])}</td>"
                    f"<td>{html.escape(concepto)}</td>"
                    f"</tr>"
                )
            body_parts.append("</table>")
        
        # Historial de montos pagados
        body_parts.append("<h2>Historial de montos pagados</h2>")
        if not paid_history:
            body_parts.append("<p>No hay montos pagados registrados.</p>")
        else:
            body_parts.append("<table>")
            body_parts.append("<tr><th>Fecha</th><th>Proyecto</th><th>A</th><th>Pago #</th><th>Monto</th><th>Moneda</th><th>Concepto</th></tr>")
            for item in paid_history:
                concepto = {
                    'comp': 'Compensación',
                    'fixed': 'Fijo',
                    'variable': 'Variable',
                    'equitable': 'Equitativo',
                    'expense': 'Reembolso gasto',
                    'personal': 'Personal'
                }.get(item['type'], item['type'])
                
                payment_link = f"<a href='/payment/debts?payment_id={item['payment_id']}'>#{item['payment_id']}</a>" if item['payment_id'] else "—"
                
                body_parts.append(
                    f"<tr>"
                    f"<td>{html.escape(item['date'])}</td>"
                    f"<td>{html.escape(item['project_name'])}</td>"
                    f"<td>{html.escape(item['to_name'])}</td>"
                    f"<td>{payment_link}</td>"
                    f"<td>{format_currency(item['amount'], item['currency'])}</td>"
                    f"<td>{html.escape(item['currency'])}</td>"
                    f"<td>{html.escape(concepto)}</td>"
                    f"</tr>"
                )
            body_parts.append("</table>")
        
        if self.has_write_access():
            body_parts.append(f"<p><a class='button' href='/participant/edit?id={participant_id}'>Editar datos personales</a></p>")
        else:
            body_parts.append("<p><span class='button disabled' title='Disponible solo para administradores'>Editar datos personales</span></p>")
        body_parts.append("<p><a class='button' href='/'>Volver al inicio</a></p>")
        
        self.respond(f"Participante: {participant['name']}", '\n'.join(body_parts))

    def handle_participants_list(self) -> None:
        """List all participants and allow creation of new ones."""
        conn = get_db_connection()
        participants = conn.execute(
            "SELECT id, name, email, dni, cuil, phone, alias FROM participants ORDER BY name"
        ).fetchall()
        conn.close()
        body_parts = []
        write_access = self.has_write_access()
        body_parts.append('<h1>Participantes</h1>')
        if write_access:
            body_parts.append('<a class="button" href="/participants/new">Crear nuevo participante</a>')
        else:
            body_parts.append("<span class='button disabled' title='Disponible solo para administradores'>Crear nuevo participante</span>")
        if not participants:
            body_parts.append('<p>No hay participantes.</p>')
        else:
            body_parts.append('<table><tr><th>ID</th><th>Nombre</th><th>Email</th><th>DNI</th><th>CUIL</th><th>Teléfono</th><th>Alias</th><th>Acciones</th></tr>')
            for p in participants:
                if write_access:
                    actions = [
                        f"<a class='button' href='/participant/edit?id={p['id']}'>Editar</a>",
                        f"<a class='button' href='/participant/delete?id={p['id']}' onclick=\"return confirm('¿Eliminar participante?');\">Eliminar</a>"
                    ]
                else:
                    actions = [
                        "<span class='button disabled' title='Disponible solo para administradores'>Editar</span>",
                        "<span class='button disabled' title='Disponible solo para administradores'>Eliminar</span>"
                    ]
                body_parts.append(
                    f"<tr><td>{p['id']}</td><td>{html.escape(p['name'])}</td>"
                    f"<td>{html.escape(p.get('email') or '')}</td>"
                    f"<td>{html.escape(p.get('dni') or '')}</td>"
                    f"<td>{html.escape(p.get('cuil') or '')}</td>"
                    f"<td>{html.escape(p.get('phone') or '')}</td>"
                    f"<td>{html.escape(p.get('alias') or '')}</td>"
                    f"<td>{' '.join(actions)}</td></tr>"
                )
            body_parts.append('</table>')
        body_parts.append('<p><a class="button" href="/">Volver</a></p>')
        body = '\n'.join(body_parts)
        self.respond('Participantes', body)

    def handle_new_participant_form(self) -> None:
        """Render form to create a new participant."""
        body = """
        <h1>Crear nuevo participante</h1>
        <form method="post" action="/participants/new">
            <label for="name">Nombre (único):</label><br>
            <input type="text" id="name" name="name" required><br>
            <label for="email">Email:</label><br>
            <input type="email" id="email" name="email"><br>
            <label for="dni">DNI:</label><br>
            <input type="text" id="dni" name="dni"><br>
            <label for="cuil">CUIL:</label><br>
            <input type="text" id="cuil" name="cuil"><br>
            <label for="phone">Teléfono:</label><br>
            <input type="text" id="phone" name="phone"><br>
            <label for="alias">Alias bancario:</label><br>
            <input type="text" id="alias" name="alias"><br>
            <fieldset>
                <legend>Monotributo (opcional)</legend>
                <label for="monotributo_annual_cost">Monto anual que paga por monotributo:</label><br>
                <input type="number" step="0.01" id="monotributo_annual_cost" name="monotributo_annual_cost" value="0.00"><br>
                <label for="monotributo_annual_income_limit">Ingreso anual máximo permitido por monotributo:</label><br>
                <input type="number" step="0.01" id="monotributo_annual_income_limit" name="monotributo_annual_income_limit" value="0.00"><br>
            </fieldset>
            <input type="submit" value="Crear participante">
        </form>
        <p><a class="button" href="/participants">Volver</a></p>
        """
        self.respond('Nuevo participante', body)

    def handle_new_participant_post(self, data: Dict[str, Any]) -> None:
        """Process creation of a new participant."""
        name = data.get('name', '').strip()
        if not name:
            self.send_error(400, 'Nombre requerido')
            return
        email = data.get('email', '').strip() or None
        dni = data.get('dni', '').strip() or None
        cuil = data.get('cuil', '').strip() or None
        phone = data.get('phone', '').strip() or None
        alias = data.get('alias', '').strip() or None
        conn = get_db_connection()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO participants (name, email, dni, cuil, phone, alias, monotributo_annual_cost, monotributo_annual_income_limit) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (name, email, dni, cuil, phone, alias,
                    float(data.get('monotributo_annual_cost') or 0.0),
                    float(data.get('monotributo_annual_income_limit') or 0.0))
                )
        except sqlite3.IntegrityError:
            conn.close()
            self.send_error(400, 'El nombre ya existe')
            return
        conn.close()
        self.redirect('/participants')

    def handle_summary(self) -> None:
        """Render a global summary across all projects showing balances for each participant by currency."""
        conn = get_db_connection()
        participants = conn.execute(
            "SELECT id, name FROM participants ORDER BY name"
        ).fetchall()
        # Build summary structure: {participant_id: {currency: {'received': , 'owed_to_others': , 'owed_from_others': }}}
        summary: Dict[int, Dict[str, Dict[str, float]]] = {}
        # Prepopulate with currencies encountered
        for p in participants:
            summary[p['id']] = {}
        # Get list of currencies from projects
        currencies = [row['currency'] for row in conn.execute("SELECT DISTINCT currency FROM projects").fetchall()]
        # Initialize summary
        for pid in summary.keys():
            for curr in currencies:
                summary[pid][curr] = {'received': 0.0, 'owed_from': 0.0, 'owed_to': 0.0}
        # Compute income from debt settlements (excluding expense reimbursements).  We intentionally
        # do not include payments directly in the income because gross income should reflect
        # amounts received for work after debts are settled.  Expense repayments are not part of
        # income.
        settlements = conn.execute(
            "SELECT ds.amount, pr.currency, d.from_participant_id AS from_id, d.to_participant_id AS to_id, d.type "
            "FROM debt_settlements ds JOIN debts d ON ds.debt_id = d.id JOIN projects pr ON d.project_id = pr.id"
        ).fetchall()
        for s in settlements:
            t = s['type']
            if t == 'expense':
                continue
            if t == 'personal':
                summary[s['to_id']][s['currency']]['received'] += s['amount']
                summary[s['from_id']][s['currency']]['received'] -= s['amount']
            else:
                summary[s['to_id']][s['currency']]['received'] += s['amount']
        # 4. Outstanding debts: compute owed_from (others owe to participant) and owed_to (participant owes to others)
        debts = conn.execute(
            "SELECT d.amount, d.settled_amount, pr.currency, d.from_participant_id AS from_id, d.to_participant_id AS to_id FROM debts d JOIN projects pr ON d.project_id = pr.id"
        ).fetchall()
        for d in debts:
            pending = d['amount'] - d['settled_amount']
            if pending <= 0:
                continue
            # to participant is owed money by from participant
            summary[d['to_id']][d['currency']]['owed_from'] += pending
            summary[d['from_id']][d['currency']]['owed_to'] += pending
        conn.close()
        # Build HTML summary table
        body_parts: List[str] = []
        body_parts.append('<h1>Resumen global de participantes</h1>')
        if not participants:
            body_parts.append('<p>No hay participantes.</p>')
        else:
            for p in participants:
                pid = p['id']
                body_parts.append(f"<h2>{html.escape(p['name'])}</h2>")
                subparts = []
                for curr in currencies:
                    rec = summary[pid][curr]['received']
                    owed_from = summary[pid][curr]['owed_from']
                    owed_to = summary[pid][curr]['owed_to']
                    if abs(rec) < 1e-6 and abs(owed_from) < 1e-6 and abs(owed_to) < 1e-6:
                        continue  # Skip currencies with zero balances
                    subparts.append(
                        f"<tr><td>{html.escape(curr)}</td>"
                        f"<td>{format_currency(rec, curr)}</td>"
                        f"<td>{format_currency(owed_from, curr)}</td>"
                        f"<td>{format_currency(owed_to, curr)}</td></tr>"
                    )
                if not subparts:
                    body_parts.append('<p>Sin movimientos.</p>')
                else:
                    body_parts.append('<table><tr><th>Moneda</th><th>Saldo recibido</th><th>Le deben</th><th>Debe</th></tr>')
                    body_parts.extend(subparts)
                    body_parts.append('</table>')
            body_parts.append('<p><a class="button" href="/">Volver</a></p>')
        body = '\n'.join(body_parts)
        self.respond('Resumen global', body)

    def respond(self, title: str, body: str) -> None:
        """Send a full HTML page to the client."""
        page = self.render_template(title, body)
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def update_project_status(self, project_id: int) -> None:
        """Calcula y guarda el estado del proyecto según pagos y deudas."""
        conn = get_db_connection()
        eps = 1e-6
        pr = conn.execute("SELECT total_amount, status FROM projects WHERE id = ?", (project_id,)).fetchone()
        if not pr:
            conn.close()
            return
        total_amount = pr['total_amount']
        total_paid = conn.execute(
            "SELECT COALESCE(SUM(amount),0.0) AS t FROM payments WHERE project_id = ?",
            (project_id,)
        ).fetchone()['t']
        pending_debts = conn.execute(
            "SELECT COUNT(*) AS c FROM debts WHERE project_id = ? AND amount > settled_amount AND type != 'personal'",
            (project_id,)
        ).fetchone()['c']

        total_assigned = conn.execute(
            "SELECT COALESCE(SUM(amount), 0.0) AS t FROM debts WHERE project_id = ? AND type != 'personal'",
            (project_id,)
        ).fetchone()['t']
        unassigned_cash = total_paid - total_assigned
        if unassigned_cash < 0 and abs(unassigned_cash) <= eps:
            unassigned_cash = 0.0

        # Decidir nuevo estado
        if total_paid + eps < total_amount:
            new_status = 'open_collecting'
            is_open = 1
        else:
            if unassigned_cash > eps:
                new_status = 'open_ready'
                is_open = 1
            elif pending_debts > 0:
                # Si ya estaba cerrado para saldar, se mantiene; si no, queda abierto listo para saldar
                new_status = 'closed_settle' if pr.get('status') == 'closed_settle' else 'open_ready'
                is_open = 0 if new_status == 'closed_settle' else 1
            else:
                new_status = 'finished'
                is_open = 0

        with conn:
            conn.execute("UPDATE projects SET status = ?, is_open = ? WHERE id = ?", (new_status, is_open, project_id))
        conn.close()



    # ----- Recalculation logic -----
    def recalculate_allocations(self, project_id: int) -> None:
        """
        MODO MANUAL: no generamos ni borramos deudas automáticamente.
        Sólo sincronizamos campos legacy (allocated_*) desde las deudas existentes
        para que ninguna vista vieja se rompa, y actualizamos el estado.
        """
        conn = get_db_connection()
        with conn:
            # Poner en cero legacy
            conn.execute(
                "UPDATE project_participants SET allocated_fixed = 0.0, allocated_variable = 0.0 WHERE project_id = ?",
                (project_id,)
            )
            conn.execute(
                "UPDATE expenses SET allocated_amount = 0.0 WHERE project_id = ?",
                (project_id,)
            )
            # Sumar asignaciones desde deudas existentes (independiente de que estén saldadas)
            rows = conn.execute(
                "SELECT to_participant_id AS pid, type, COALESCE(SUM(amount),0.0) AS a "
                "FROM debts WHERE project_id = ? GROUP BY to_participant_id, type",
                (project_id,)
            ).fetchall()
            for r in rows:
                if r['type'] == 'fixed':
                    conn.execute(
                        "UPDATE project_participants SET allocated_fixed = allocated_fixed + ? "
                        "WHERE project_id = ? AND participant_id = ? AND removed = 0",
                        (r['a'] or 0.0, project_id, r['pid'])
                    )
                elif r['type'] in ('variable','equitable'):
                    conn.execute(
                        "UPDATE project_participants SET allocated_variable = allocated_variable + ? "
                        "WHERE project_id = ? AND participant_id = ? AND removed = 0",
                        (r['a'] or 0.0, project_id, r['pid'])
                    )
            # Gastos
            rows_e = conn.execute(
                "SELECT expense_id, COALESCE(SUM(amount),0.0) AS a "
                "FROM debts WHERE project_id = ? AND type = 'expense' AND expense_id IS NOT NULL "
                "GROUP BY expense_id",
                (project_id,)
            ).fetchall()
            for r in rows_e:
                conn.execute("UPDATE expenses SET allocated_amount = ? WHERE id = ?", (r['a'] or 0.0, r['expense_id']))
        conn.close()
        self.update_project_status(project_id)


def run(server_class=http.server.HTTPServer, handler_class=FinanceHandler) -> None:
    """Start the HTTP server."""
    init_db()
    server_address = ('', 8000)
    httpd = server_class(server_address, handler_class)
    print('Servidor iniciado en http://127.0.0.1:8000')
    webbrowser.open('http://127.0.0.1:8000')
    httpd.serve_forever()


if __name__ == '__main__':
    run()
