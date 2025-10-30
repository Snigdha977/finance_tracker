from flask import Flask, render_template, request, jsonify, send_file
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, date, timedelta
import io, csv
import pandas as pd

app = Flask(__name__, template_folder="templates")
app.config['SQLALCHEMY_DATABASE_URI'] = "sqlite:///finance.db"
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

# -------------------
# Models
# -------------------
class Transaction(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    tdate = db.Column(db.Date, nullable=False, default=date.today)
    amount = db.Column(db.Float, nullable=False)
    category = db.Column(db.String(100), nullable=False)
    ttype = db.Column(db.String(10), nullable=False)  # 'income' or 'expense'
    note = db.Column(db.String(300), nullable=True)

class Budget(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    category = db.Column(db.String(100), unique=True, nullable=False)
    amount = db.Column(db.Float, nullable=False)

# -------------------
# Helpers
# -------------------
def month_range(y, m):
    start = date(y, m, 1)
    if m == 12:
        end = date(y+1, 1, 1)
    else:
        end = date(y, m+1, 1)
    return start, end

def daterange(start_date, end_date):
    for n in range(int((end_date - start_date).days)):
        yield start_date + timedelta(n)

# -------------------
# Routes
# -------------------
@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/add_transaction", methods=["POST"])
def add_transaction():
    data = request.json
    try:
        tdate = datetime.strptime(data.get("date"), "%Y-%m-%d").date() if data.get("date") else date.today()
        amount = float(data["amount"])
        category = data.get("category", "Uncategorized")
        ttype = data.get("type", "expense")
        note = data.get("note", "")
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 400

    tx = Transaction(tdate=tdate, amount=amount, category=category, ttype=ttype, note=note)
    db.session.add(tx)
    db.session.commit()
    return jsonify({"success": True, "message": "Transaction added", "id": tx.id})

@app.route("/api/set_budget", methods=["POST"])
def set_budget():
    data = request.json
    cat = data.get("category")
    amount = float(data.get("amount", 0))
    if not cat:
        return jsonify({"success": False, "error": "Provide category"}), 400
    b = Budget.query.filter_by(category=cat).first()
    if b:
        b.amount = amount
    else:
        b = Budget(category=cat, amount=amount)
        db.session.add(b)
    db.session.commit()
    return jsonify({"success": True, "message": "Budget set"})

@app.route("/api/transactions", methods=["GET"])
def get_transactions():
    month = request.args.get("month", type=int)
    year = request.args.get("year", type=int)
    q = Transaction.query
    if month and year:
        start, end = month_range(year, month)
        q = q.filter(Transaction.tdate >= start, Transaction.tdate < end)
    txs = q.order_by(Transaction.tdate.desc()).all()
    out = []
    for t in txs:
        out.append({
            "id": t.id,
            "date": t.tdate.isoformat(),
            "amount": t.amount,
            "category": t.category,
            "type": t.ttype,
            "note": t.note or ""
        })
    return jsonify(out)

@app.route("/api/summary", methods=["GET"])
def summary():
    # produce monthly summary plus clear series for chart
    today = date.today()
    month = request.args.get("month", today.month, type=int)
    year = request.args.get("year", today.year, type=int)
    start, end = month_range(year, month)
    txs = Transaction.query.filter(Transaction.tdate >= start, Transaction.tdate < end).all()

    income = sum(t.amount for t in txs if t.ttype == "income")
    expense = sum(t.amount for t in txs if t.ttype == "expense")

    # category breakdown for expenses
    cat_breakdown = {}
    for t in txs:
        if t.ttype == "expense":
            cat_breakdown.setdefault(t.category, 0.0)
            cat_breakdown[t.category] += t.amount

    # build time series (daily) of cumulative balance for the month (include days with zero)
    # start from 0 and add incomes, subtract expenses by date
    daily = {}
    for single_date in daterange(start, end):
        daily[single_date] = 0.0
    for t in txs:
        daily[t.tdate] += (t.amount if t.ttype == "income" else -t.amount)
    # cumulative
    dates = []
    balances = []
    cum = 0.0
    for d in sorted(daily.keys()):
        cum += daily[d]
        dates.append(d.isoformat())
        balances.append(round(cum, 2))

    budgets = {b.category: b.amount for b in Budget.query.all()}

    return jsonify({
        "month": month, "year": year,
        "income": round(income,2),
        "expense": round(expense,2),
        "category_breakdown": {k: round(v,2) for k,v in cat_breakdown.items()},
        "series": [{"date": dates[i], "balance": balances[i]} for i in range(len(dates))],
        "budgets": budgets
    })

@app.route("/api/recommendations", methods=["GET"])
def recommendations():
    today = date.today()
    month = request.args.get("month", today.month, type=int)
    year = request.args.get("year", today.year, type=int)
    start, end = month_range(year, month)
    txs = Transaction.query.filter(Transaction.tdate >= start, Transaction.tdate < end).all()
    income = sum(t.amount for t in txs if t.ttype == "income")
    expense = sum(t.amount for t in txs if t.ttype == "expense")
    categories = {}
    for t in txs:
        if t.ttype=="expense":
            categories.setdefault(t.category,0.0)
            categories[t.category] += t.amount
    budgets = {b.category: b.amount for b in Budget.query.all()}

    recs = []
    if expense > income:
        recs.append("Your total expenses exceed income this month — consider reducing non-essential spending or increasing income.")
    # category over budget
    for cat, spent in categories.items():
        if cat in budgets and spent > budgets[cat]:
            recs.append(f"Spending in '{cat}' is {spent:.2f} which is above the budget {budgets[cat]:.2f}. Consider reducing it by {(spent-budgets[cat]):.2f}.")
    # top expense categories suggestion
    top = sorted(categories.items(), key=lambda x: x[1], reverse=True)[:3]
    if top:
        recs.append("Top expense categories: " + ", ".join([f"{k} ({v:.2f})" for k,v in top]))
    if not recs:
        recs.append("No immediate issues. Keep tracking; try setting budgets for top expense categories.")
    return jsonify({"recommendations": recs})

@app.route("/export_csv", methods=["GET"])
def export_csv():
    txs = Transaction.query.order_by(Transaction.tdate.desc()).all()
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["id", "date", "type", "amount", "category", "note"])
    for t in txs:
        cw.writerow([t.id, t.tdate.isoformat(), t.ttype, t.amount, t.category, t.note or ""])
    mem = io.BytesIO()
    mem.write(si.getvalue().encode("utf-8"))
    mem.seek(0)
    return send_file(mem, as_attachment=True, download_name="transactions.csv", mimetype="text/csv")

# -------------------
# Run
# -------------------
if __name__ == "__main__":
    with app.app_context():
        db.create_all()
    app.run(debug=True)
