from flask import Flask, render_template, request, redirect, url_for, session, jsonify
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
import sqlite3
import os

app = Flask(__name__)
app.secret_key = os.urandom(24)

def get_db():
    conn = sqlite3.connect('dsa_tracker.db')
    conn.row_factory = sqlite3.Row
    return conn

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated

@app.route('/')
def index():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        
        conn = get_db()
        if conn.execute('SELECT id FROM users WHERE username = ?', (username,)).fetchone():
            return render_template('register.html', error='Username already exists')
        
        conn.execute('INSERT INTO users (username, password) VALUES (?, ?)',
                    (username, generate_password_hash(password)))
        conn.commit()
        conn.close()
        return redirect(url_for('login'))
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password']
        
        conn = get_db()
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()
        
        if user and check_password_hash(user['password'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            return redirect(url_for('dashboard'))
        return render_template('login.html', error='Invalid credentials')
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/dashboard')
@login_required
def dashboard():
    conn = get_db()
    
    total = conn.execute('SELECT COUNT(*) as cnt FROM questions').fetchone()['cnt']
    solved = conn.execute('SELECT COUNT(DISTINCT question_id) as cnt FROM user_progress WHERE user_id = ?', 
                         (session['user_id'],)).fetchone()['cnt']
    
    difficulty_stats = conn.execute('''
        SELECT q.difficulty, COUNT(DISTINCT up.question_id) as solved, 
               COUNT(DISTINCT q.id) as total
        FROM questions q
        LEFT JOIN user_progress up ON q.id = up.question_id AND up.user_id = ?
        GROUP BY q.difficulty
    ''', (session['user_id'],)).fetchall()
    
    topic_stats = conn.execute('''
        SELECT q.topic, COUNT(DISTINCT up.question_id) as solved, 
               COUNT(DISTINCT q.id) as total
        FROM questions q
        LEFT JOIN user_progress up ON q.id = up.question_id AND up.user_id = ?
        GROUP BY q.topic
        ORDER BY q.topic
    ''', (session['user_id'],)).fetchall()
    
    company_stats = conn.execute('''
        SELECT c.name, COUNT(DISTINCT up.question_id) as solved,
               COUNT(DISTINCT qc.question_id) as total
        FROM companies c
        JOIN question_companies qc ON c.id = qc.company_id
        LEFT JOIN user_progress up ON qc.question_id = up.question_id AND up.user_id = ?
        GROUP BY c.name
    ''', (session['user_id'],)).fetchall()
    
    conn.close()
    
    return render_template('dashboard.html', 
                         total=total, solved=solved,
                         difficulty_stats=difficulty_stats,
                         topic_stats=topic_stats,
                         company_stats=company_stats)

@app.route('/questions')
@login_required
def questions():
    conn = get_db()
    
    topic = request.args.get('topic', '')
    difficulty = request.args.get('difficulty', '')
    company = request.args.get('company', '')
    search = request.args.get('search', '')
    
    # Get all questions with solved status and companies
    query = '''
        SELECT q.*, 
               CASE WHEN up.id IS NOT NULL THEN 1 ELSE 0 END as is_solved,
               GROUP_CONCAT(DISTINCT c.name) as companies
        FROM questions q
        LEFT JOIN user_progress up ON q.id = up.question_id AND up.user_id = ?
        LEFT JOIN question_companies qc ON q.id = qc.question_id
        LEFT JOIN companies c ON qc.company_id = c.id
        WHERE 1=1
    '''
    params = [session['user_id']]
    
    if topic:
        query += ' AND q.topic = ?'
        params.append(topic)
    if difficulty:
        query += ' AND q.difficulty = ?'
        params.append(difficulty)
    if company:
        query += ' AND c.name = ?'
        params.append(company)
    if search:
        query += ' AND q.title LIKE ?'
        params.append(f'%{search}%')
    
    query += ' GROUP BY q.id ORDER BY q.id'
    
    all_questions = conn.execute(query, params).fetchall()
    
    # Group by topic and pattern
    grouped = {}
    for q in all_questions:
        if q['topic'] not in grouped:
            grouped[q['topic']] = {}
        if q['pattern'] not in grouped[q['topic']]:
            grouped[q['topic']][q['pattern']] = []
        grouped[q['topic']][q['pattern']].append(q)
    
    # Calculate topic progress
    topic_progress = {}
    for t in grouped:
        total = sum(len(grouped[t][p]) for p in grouped[t])
        solved = sum(1 for p in grouped[t] for q in grouped[t][p] if q['is_solved'])
        topic_progress[t] = {'solved': solved, 'total': total}
    
    topics = conn.execute('SELECT DISTINCT topic FROM questions ORDER BY topic').fetchall()
    companies_list = conn.execute('SELECT name FROM companies ORDER BY name').fetchall()
    
    conn.close()
    
    return render_template('questions.html', 
                         grouped_questions=grouped,
                         topic_progress=topic_progress,
                         topics=topics, companies=companies_list,
                         selected_topic=topic,
                         selected_difficulty=difficulty, selected_company=company,
                         search_query=search)

@app.route('/question/<int:qid>')
@login_required
def question_detail(qid):
    conn = get_db()
    
    question = conn.execute('SELECT * FROM questions WHERE id = ?', (qid,)).fetchone()
    if not question:
        return redirect(url_for('questions'))
    
    companies = conn.execute('''
        SELECT c.name FROM companies c
        JOIN question_companies qc ON c.id = qc.company_id
        WHERE qc.question_id = ?
    ''', (qid,)).fetchall()
    
    progress = conn.execute('''
        SELECT * FROM user_progress 
        WHERE user_id = ? AND question_id = ?
    ''', (session['user_id'], qid)).fetchone()
    
    # Get next/prev questions in same pattern
    next_q = conn.execute('''
        SELECT id FROM questions 
        WHERE topic = ? AND pattern = ? AND id > ?
        ORDER BY id LIMIT 1
    ''', (question['topic'], question['pattern'], qid)).fetchone()
    
    prev_q = conn.execute('''
        SELECT id FROM questions 
        WHERE topic = ? AND pattern = ? AND id < ?
        ORDER BY id DESC LIMIT 1
    ''', (question['topic'], question['pattern'], qid)).fetchone()
    
    conn.close()
    
    return render_template('question_detail.html', 
                         question=question, 
                         companies=companies,
                         progress=progress,
                         next_q=next_q,
                         prev_q=prev_q)

@app.route('/save_progress/<int:qid>', methods=['POST'])
@login_required
def save_progress(qid):
    data = request.json
    conn = get_db()
    
    existing = conn.execute('SELECT id FROM user_progress WHERE user_id = ? AND question_id = ?',
                           (session['user_id'], qid)).fetchone()
    
    if existing:
        conn.execute('''
            UPDATE user_progress 
            SET code = ?, time_complexity = ?, space_complexity = ?, notes = ?
            WHERE user_id = ? AND question_id = ?
        ''', (data.get('code', ''), data.get('tc', ''), data.get('sc', ''), 
              data.get('notes', ''), session['user_id'], qid))
    else:
        conn.execute('''
            INSERT INTO user_progress (user_id, question_id, code, time_complexity, space_complexity, notes)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (session['user_id'], qid, data.get('code', ''), 
              data.get('tc', ''), data.get('sc', ''), data.get('notes', '')))
    
    conn.commit()
    conn.close()
    return jsonify({'success': True})

@app.route('/toggle_solved/<int:qid>', methods=['POST'])
@login_required
def toggle_solved(qid):
    conn = get_db()
    
    existing = conn.execute('SELECT id FROM user_progress WHERE user_id = ? AND question_id = ?',
                           (session['user_id'], qid)).fetchone()
    
    if existing:
        conn.execute('DELETE FROM user_progress WHERE user_id = ? AND question_id = ?',
                    (session['user_id'], qid))
        status = 'unmarked'
    else:
        conn.execute('INSERT INTO user_progress (user_id, question_id) VALUES (?, ?)',
                    (session['user_id'], qid))
        status = 'marked'
    
    conn.commit()
    conn.close()
    return jsonify({'success': True, 'status': status})

if __name__ == '__main__':
    app.run(debug=True, threaded=True)
