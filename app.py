"""A4 CELL — Gestão Integrada. Backend Flask + SQLAlchemy (SQLite dev / PostgreSQL prod)."""
import os, csv, io, secrets, shutil
from time import time
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, request, session, jsonify, send_from_directory, Response, abort
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__, static_folder="static")
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY", "troque-esta-chave-em-producao"),
    SQLALCHEMY_DATABASE_URI=os.getenv("DATABASE_URL", "sqlite:///a4cell.db").replace("postgres://", "postgresql://"),
    SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("HTTPS", "0") == "1")
db = SQLAlchemy(app)
ST = ["Recebido", "Em avaliação", "Aguardando aprovação", "Aguardando peça", "Em reparo", "Concluído", "Entregue", "Cancelado"]
CH = {"kind": ("peca", "tela"), "role": ("admin", "atendente", "tecnico"), "status": ST}
now = datetime.utcnow


class Base(db.Model):
    __abstract__ = True
    id = db.Column(db.Integer, primary_key=True)
    def to_dict(s):
        return {c.name: (getattr(s, c.name).isoformat() if isinstance(getattr(s, c.name), datetime) else getattr(s, c.name))
                for c in s.__table__.columns if c.name != "pw"}

class User(Base):
    username = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(80), nullable=False)
    role = db.Column(db.String(12), nullable=False)
    pw = db.Column(db.String(255), nullable=False)
    active = db.Column(db.Boolean, default=True)

class Customer(Base):
    name = db.Column(db.String(120), nullable=False)
    phone = db.Column(db.String(30), nullable=False, index=True)
    cpf = db.Column(db.String(20)); address = db.Column(db.String(200))
    active = db.Column(db.Boolean, default=True); created_at = db.Column(db.DateTime, default=now)

class Supplier(Base):
    name = db.Column(db.String(120), nullable=False)
    contact = db.Column(db.String(80)); phone = db.Column(db.String(30)); whatsapp = db.Column(db.String(30))
    email = db.Column(db.String(120)); address = db.Column(db.String(200)); cnpj = db.Column(db.String(20))
    notes = db.Column(db.Text); active = db.Column(db.Boolean, default=True)

class Item(Base):  # kind: peca | tela (controles independentes)
    kind = db.Column(db.String(5), nullable=False, index=True)
    code = db.Column(db.String(40), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(60)); brand = db.Column(db.String(60)); model = db.Column(db.String(80))
    tech = db.Column(db.String(30)); quality = db.Column(db.String(40))
    supplier_id = db.Column(db.Integer, db.ForeignKey("supplier.id"))
    qty = db.Column(db.Integer, default=0, nullable=False); min_qty = db.Column(db.Integer, default=0)
    cost = db.Column(db.Float, default=0); price = db.Column(db.Float, default=0)
    location = db.Column(db.String(60)); notes = db.Column(db.Text)
    active = db.Column(db.Boolean, default=True); created_at = db.Column(db.DateTime, default=now)
    supplier = db.relationship(Supplier)
    def to_dict(s):
        r = super().to_dict(); r["supplier_name"] = s.supplier.name if s.supplier else ""
        r["low"] = s.qty <= (s.min_qty or 0); return r

class Movement(Base):
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False, index=True)
    kind = db.Column(db.String(6), nullable=False)  # in | out | adjust
    qty = db.Column(db.Integer, nullable=False); reason = db.Column(db.String(200))
    order_id = db.Column(db.Integer); user = db.Column(db.String(80)); created_at = db.Column(db.DateTime, default=now)
    item = db.relationship(Item)
    def to_dict(s):
        r = super().to_dict(); r["item_name"] = f"{s.item.code} — {s.item.name}"; return r

class Order(Base):
    customer_id = db.Column(db.Integer, db.ForeignKey("customer.id"), nullable=False, index=True)
    device_type = db.Column(db.String(20)); brand = db.Column(db.String(60)); model = db.Column(db.String(80))
    imei = db.Column(db.String(40)); color = db.Column(db.String(30)); condition = db.Column(db.String(120))
    accessories = db.Column(db.String(160)); defect = db.Column(db.Text, nullable=False)
    diagnosis = db.Column(db.Text); service = db.Column(db.Text)
    tech_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    labor = db.Column(db.Float, default=0); status = db.Column(db.String(24), default="Recebido", index=True)
    due = db.Column(db.String(10)); notes = db.Column(db.Text); created_at = db.Column(db.DateTime, default=now)
    customer = db.relationship(Customer); tech = db.relationship(User)
    parts = db.relationship("OrderPart", backref="order", lazy="selectin")
    def pt(s): return round(sum(p.qty * p.unit_price for p in s.parts if not p.returned), 2)
    def to_dict(s):
        r = super().to_dict()
        r.update(customer_name=s.customer.name, customer_phone=s.customer.phone, tech_name=s.tech.name if s.tech else "",
                 parts_total=s.pt(), total=round((s.labor or 0) + s.pt(), 2)); return r

class OrderPart(Base):
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"), nullable=False)
    item_id = db.Column(db.Integer, db.ForeignKey("item.id"), nullable=False)
    qty = db.Column(db.Integer, nullable=False); unit_price = db.Column(db.Float, default=0)
    returned = db.Column(db.Boolean, default=False)
    item = db.relationship(Item)

class Audit(Base):
    user = db.Column(db.String(80)); action = db.Column(db.String(60)); entity = db.Column(db.String(30))
    ref = db.Column(db.Integer); detail = db.Column(db.String(300)); created_at = db.Column(db.DateTime, default=now)


# ---------- infraestrutura ----------
def cur():
    u = session.get("uid"); return db.session.get(User, u) if u else None

def need(*roles):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            u = cur()
            if not u or not u.active: return jsonify(error="Não autenticado"), 401
            if roles and u.role not in roles: return jsonify(error="Sem permissão"), 403
            if request.method != "GET" and request.headers.get("X-CSRF") != session.get("csrf"):
                return jsonify(error="Token CSRF inválido"), 403
            return f(*a, **k)
        return w
    return deco

def log(action, entity, ref, detail=""):
    u = cur(); db.session.add(Audit(user=u.name if u else "-", action=action, entity=entity, ref=ref, detail=str(detail)[:300]))

@app.errorhandler(ValueError)
def _ve(e): db.session.rollback(); return jsonify(error=str(e)), 400
@app.errorhandler(IntegrityError)
def _ie(e): db.session.rollback(); return jsonify(error="Registro duplicado (ex.: código já existe) ou inválido"), 400
@app.errorhandler(HTTPException)
def _he(e): return jsonify(error=e.description), e.code

def pick(M, F, d):
    o = {}
    for k in F:
        if k not in d: continue
        v, t = d[k], M.__table__.c[k].type
        if v in ("", None): v = None
        elif isinstance(t, db.Integer): v = int(v)
        elif isinstance(t, db.Float): v = float(str(v).replace(",", "."))
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v < 0: raise ValueError("Valores não podem ser negativos")
        if k in CH and v is not None and v not in CH[k]: raise ValueError(f"Valor inválido para {k}")
        o[k] = v
    return o

def required(M, F, o):
    miss = [k for k in F if not M.__table__.c[k].nullable and M.__table__.c[k].default is None and o.get(k) is None]
    if miss: raise ValueError("Campo obrigatório: " + ", ".join(miss))

def pwd(p):
    if not p or len(p) < 8: raise ValueError("Senha com no mínimo 8 caracteres")
    return generate_password_hash(p)

def move(it, kind, qty, reason, oid=None):
    """Única porta de entrada de estoque. Saída é atômica (UPDATE condicional) e sempre gera histórico."""
    qty = int(qty)
    if kind == "adjust":
        if qty < 0: raise ValueError("Quantidade inválida")
        it.qty = qty
    else:
        if qty <= 0: raise ValueError("Quantidade inválida")
        if kind == "out":
            if not Item.query.filter(Item.id == it.id, Item.qty >= qty).update({"qty": Item.qty - qty}):
                raise ValueError(f"Estoque insuficiente (disponível: {it.qty})")
        else: it.qty += qty
    db.session.add(Movement(item_id=it.id, kind=kind, qty=qty, reason=reason, order_id=oid, user=cur().name))
    db.session.flush(); db.session.refresh(it)
    log({"in": "Entrada", "out": "Saída", "adjust": "Ajuste"}[kind], "item", it.id, f"{it.code} qtd {qty} — {reason}")

FAIL = {}
@app.post("/api/login")
def login():
    ip = request.remote_addr; t = [x for x in FAIL.get(ip, []) if x > time() - 300]
    if len(t) >= 5: return jsonify(error="Muitas tentativas. Aguarde alguns minutos."), 429
    d = request.json or {}
    u = User.query.filter_by(username=(d.get("username") or "").strip().lower(), active=True).first()
    if not u or not check_password_hash(u.pw, d.get("password") or ""):
        FAIL[ip] = t + [time()]; return jsonify(error="Usuário ou senha inválidos"), 401
    session.clear(); session.update(uid=u.id, csrf=secrets.token_hex(16)); log("Login", "user", u.id); db.session.commit()
    return jsonify(user=u.to_dict(), csrf=session["csrf"])

@app.post("/api/logout")
def logout(): session.clear(); return jsonify(ok=1)

@app.get("/api/me")
def me():
    u = cur()
    return (jsonify(user=u.to_dict(), csrf=session["csrf"]) if u else (jsonify(error="x"), 401))

@app.get("/")
def index(): return send_from_directory("static", "index.html")

# ---------- CRUD genérico: clientes, fornecedores, itens (peças/telas), usuários ----------
CFG = {
    "customers": (Customer, ["name", "phone", "cpf", "address"], ("name", "phone", "cpf"), ("admin", "atendente")),
    "suppliers": (Supplier, ["name", "contact", "phone", "whatsapp", "email", "address", "cnpj", "notes"], ("name", "contact", "cnpj"), ("admin",)),
    "items": (Item, ["kind", "code", "name", "category", "brand", "model", "tech", "quality", "supplier_id", "min_qty", "cost", "price", "location", "notes"], ("code", "name", "model", "brand"), ("admin",)),
    "users": (User, ["username", "name", "role"], ("username", "name"), ("admin",)),
}
def guard(res):
    if res not in CFG: abort(404, "Recurso inexistente")
    u = cur()
    if (request.method != "GET" and u.role not in CFG[res][3]) or (res == "users" and u.role != "admin"): abort(403, "Sem permissão")
    return CFG[res]

@app.get("/api/<res>")
@need()
def lst(res):
    M, F, S, _ = guard(res); a = request.args; q = M.query.filter_by(active=True)
    if a.get("q"): q = q.filter(db.or_(*[getattr(M, c).ilike(f"%{a['q']}%") for c in S]))
    for k in ("kind", "supplier_id"):
        if a.get(k) and hasattr(M, k): q = q.filter(getattr(M, k) == a[k])
    if a.get("low") == "1" and res == "items": q = q.filter(Item.qty <= Item.min_qty)
    per = min(int(a.get("per", 15)), 500); p = max(int(a.get("page", 1)), 1)
    return jsonify(rows=[r.to_dict() for r in q.order_by(M.id.desc()).offset((p - 1) * per).limit(per)], total=q.count())

@app.post("/api/<res>")
@need()
def create(res):
    M, F, S, _ = guard(res); d = request.json or {}; o = pick(M, F, d); required(M, F, o)
    if res == "users": o["pw"] = pwd(d.get("password")); o["username"] = o["username"].strip().lower()
    if res == "customers" and Customer.query.filter_by(name=o["name"], phone=o["phone"], active=True).first():
        raise ValueError("Cliente já cadastrado (mesmo nome e telefone)")
    r = M(**o); db.session.add(r); db.session.flush()
    if res == "items" and int(d.get("qty") or 0) > 0: move(r, "in", d["qty"], "Estoque inicial")
    log("Criou", res, r.id, o.get("name")); db.session.commit(); return jsonify(r.to_dict()), 201

@app.put("/api/<res>/<int:i>")
@need()
def upd(res, i):
    M, F, S, _ = guard(res); d = request.json or {}; r = db.get_or_404(M, i)
    for k, v in pick(M, F, d).items(): setattr(r, k, v)
    if res == "users" and d.get("password"): r.pw = pwd(d["password"])
    log("Alterou", res, i); db.session.commit(); return jsonify(r.to_dict())

@app.delete("/api/<res>/<int:i>")
@need()
def inactivate(res, i):  # exclusão segura: inativa e preserva histórico
    M, *_ = guard(res); r = db.get_or_404(M, i)
    if res == "users" and i == cur().id: raise ValueError("Você não pode inativar a si mesmo")
    r.active = False; log("Inativou", res, i); db.session.commit(); return jsonify(ok=1)

@app.get("/api/techs")
@need()
def techs(): return jsonify(rows=[{"id": u.id, "name": u.name} for u in User.query.filter(User.role.in_(["tecnico", "admin"]), User.active)])

# ---------- Estoque ----------
@app.post("/api/items/<int:i>/move")
@need("admin")
def item_move(i):
    d = request.json or {}; it = db.get_or_404(Item, i)
    if d.get("kind") not in ("in", "out", "adjust"): raise ValueError("Tipo inválido")
    move(it, d["kind"], d.get("qty") or 0, (d.get("reason") or "Sem motivo informado")); db.session.commit()
    return jsonify(it.to_dict())

@app.get("/api/movements")
@need()
def movements():
    a = request.args; q = Movement.query.join(Item)
    if a.get("item_id"): q = q.filter(Movement.item_id == a["item_id"])
    if a.get("q"): q = q.filter(db.or_(Item.name.ilike(f"%{a['q']}%"), Item.code.ilike(f"%{a['q']}%"), Movement.reason.ilike(f"%{a['q']}%")))
    p = max(int(a.get("page", 1)), 1)
    return jsonify(rows=[m.to_dict() for m in q.order_by(Movement.id.desc()).offset((p - 1) * 15).limit(15)], total=q.count())

# ---------- Ordens de Serviço ----------
OF = ["customer_id", "device_type", "brand", "model", "imei", "color", "condition", "accessories", "defect", "diagnosis", "service", "tech_id", "labor", "status", "due", "notes"]
TF = ["diagnosis", "service", "status", "notes"]
def chk(o, u):
    if u.role == "tecnico" and o.tech_id != u.id: abort(403, "OS não atribuída a você")

@app.get("/api/orders")
@need()
def o_list():
    u, a = cur(), request.args; q = Order.query.join(Customer)
    if u.role == "tecnico": q = q.filter(Order.tech_id == u.id)
    if a.get("status"): q = q.filter(Order.status == a["status"])
    if a.get("customer_id"): q = q.filter(Order.customer_id == a["customer_id"])
    s = a.get("q", "").strip().lstrip("#")
    if s: q = q.filter(db.or_(Customer.name.ilike(f"%{s}%"), Customer.phone.ilike(f"%{s}%"), *( [Order.id == int(s)] if s.isdigit() else [])))
    p = max(int(a.get("page", 1)), 1)
    return jsonify(rows=[o.to_dict() for o in q.order_by(Order.id.desc()).offset((p - 1) * 15).limit(15)], total=q.count())

@app.post("/api/orders")
@need("admin", "atendente")
def o_new():
    o = pick(Order, OF, request.json or {}); required(Order, OF, o)
    if not o.get("customer_id") or not db.session.get(Customer, o["customer_id"]): raise ValueError("Cliente inválido")
    o["status"] = o.get("status") or "Recebido"; r = Order(**o); db.session.add(r); db.session.flush()
    log("Abriu OS", "order", r.id, f"Cliente #{r.customer_id}"); db.session.commit(); return jsonify(r.to_dict()), 201

@app.get("/api/orders/<int:i>")
@need()
def o_get(i):
    o = db.get_or_404(Order, i); chk(o, cur())
    hist = Audit.query.filter_by(entity="order", ref=i).order_by(Audit.id.desc()).all()
    return jsonify(order=o.to_dict(), history=[h.to_dict() for h in hist], customer=o.customer.to_dict(),
                   parts=[dict(id=p.id, item=f"{p.item.code} — {p.item.name}", kind=p.item.kind, qty=p.qty, unit_price=p.unit_price, returned=p.returned) for p in o.parts])

@app.put("/api/orders/<int:i>")
@need()
def o_put(i):
    u = cur(); o = db.get_or_404(Order, i); chk(o, u)
    if o.status == "Cancelado": raise ValueError("OS cancelada não pode ser alterada")
    new = pick(Order, TF if u.role == "tecnico" else OF, request.json or {}); old = o.status
    for k, v in new.items(): setattr(o, k, v)
    if o.status == "Cancelado" and old != "Cancelado":  # devolve ao estoque tudo que foi baixado
        for p in o.parts:
            if not p.returned: move(p.item, "in", p.qty, f"Cancelamento da OS #{o.id}", o.id); p.returned = True
    log("Status" if o.status != old else "Alterou", "order", i, f"{old} → {o.status}" if o.status != old else "Dados atualizados")
    db.session.commit(); return jsonify(o.to_dict())

@app.post("/api/orders/<int:i>/parts")
@need()
def o_part(i):
    u = cur(); o = db.get_or_404(Order, i); chk(o, u); d = request.json or {}
    if o.status in ("Entregue", "Cancelado"): raise ValueError("OS encerrada: não é possível adicionar peças")
    it = db.get_or_404(Item, int(d.get("item_id") or 0)); qty = int(d.get("qty") or 1)
    move(it, "out", qty, f"Uso na OS #{o.id}", o.id)  # baixa + histórico na mesma transação
    p = next((x for x in o.parts if x.item_id == it.id and not x.returned), None)  # evita linha duplicada
    if p: p.qty += qty
    else: db.session.add(OrderPart(order_id=o.id, item_id=it.id, qty=qty, unit_price=it.price or 0))
    log("Peça", "order", i, f"{it.code} x{qty}"); db.session.commit(); return jsonify(ok=1)

@app.delete("/api/orders/<int:i>/parts/<int:pid>")
@need()
def o_part_del(i, pid):
    o = db.get_or_404(Order, i); chk(o, cur()); p = db.get_or_404(OrderPart, pid)
    if p.order_id != i: abort(404, "Peça não pertence à OS")
    if o.status in ("Entregue", "Cancelado"): raise ValueError("OS encerrada")
    if not p.returned: move(p.item, "in", p.qty, f"Remoção da OS #{i}", i)
    db.session.delete(p); log("Removeu peça", "order", i, p.item.code); db.session.commit(); return jsonify(ok=1)

# ---------- Dashboard / Auditoria / Relatórios ----------
@app.get("/api/dashboard")
@need()
def dash():
    since = now() - timedelta(days=180); mon = lambda d: d.strftime("%m/%Y")
    by = dict(db.session.query(Order.status, db.func.count()).group_by(Order.status).all())
    om, mv = {}, {"in": {}, "out": {}}
    for (c,) in db.session.query(Order.created_at).filter(Order.created_at >= since): om[mon(c)] = om.get(mon(c), 0) + 1
    for k, q, c in db.session.query(Movement.kind, Movement.qty, Movement.created_at).filter(Movement.created_at >= since, Movement.kind.in_(["in", "out"])):
        mv[k][mon(c)] = mv[k].get(mon(c), 0) + q
    stock = lambda kd: db.session.query(db.func.coalesce(db.func.sum(Item.qty), 0)).filter(Item.kind == kd, Item.active).scalar()
    def top(kd):
        r = db.session.query(Item.name, db.func.sum(OrderPart.qty)).join(OrderPart, OrderPart.item_id == Item.id).filter(Item.kind == kd, OrderPart.returned == False).group_by(Item.name).order_by(db.func.sum(OrderPart.qty).desc()).limit(5).all()
        return [[a, int(b)] for a, b in r]
    low = Item.query.filter(Item.active, Item.qty <= Item.min_qty).all()
    return jsonify(by_status=by, total_orders=sum(by.values()), customers=Customer.query.filter_by(active=True).count(),
                   parts=int(stock("peca")), screens=int(stock("tela")), low=[i.to_dict() for i in low[:10]], low_count=len(low),
                   orders_month=om, mov_in=mv["in"], mov_out=mv["out"], top_parts=top("peca"), top_screens=top("tela"),
                   last_moves=[m.to_dict() for m in Movement.query.order_by(Movement.id.desc()).limit(6)],
                   last_orders=[o.to_dict() for o in Order.query.order_by(Order.id.desc()).limit(6)])

@app.get("/api/audit")
@need("admin")
def audit():
    p = max(int(request.args.get("page", 1)), 1); q = Audit.query
    if request.args.get("q"): q = q.filter(Audit.detail.ilike(f"%{request.args['q']}%"))
    return jsonify(rows=[a.to_dict() for a in q.order_by(Audit.id.desc()).offset((p - 1) * 15).limit(15)], total=q.count())

def rng(col, q):
    a = request.args
    if a.get("from"): q = q.filter(col >= datetime.fromisoformat(a["from"]))
    if a.get("to"): q = q.filter(col < datetime.fromisoformat(a["to"]) + timedelta(days=1))
    return q
d8 = lambda d: d.strftime("%d/%m/%Y %H:%M")

@app.get("/api/reports/<n>")
@need("admin")
def report(n):
    a = request.args
    if n in ("orders", "costs"):
        q = rng(Order.created_at, Order.query)
        if a.get("status"): q = q.filter_by(status=a["status"])
        os_ = q.order_by(Order.id.desc()).all()
        if n == "orders":
            cols = ["OS", "Data", "Cliente", "Aparelho", "Status", "Peças (R$)", "Mão de obra (R$)", "Total (R$)"]
            rows = [[o.id, d8(o.created_at), o.customer.name, f"{o.brand or ''} {o.model or ''}".strip(), o.status, o.pt(), o.labor or 0, round((o.labor or 0) + o.pt(), 2)] for o in os_]
        else:
            g = {}
            for o in os_:
                r = g.setdefault(o.status, [o.status, 0, 0, 0]); r[1] += 1; r[2] += o.pt(); r[3] += o.labor or 0
            cols = ["Status", "Qtd. OS", "Peças (R$)", "Mão de obra (R$)"]; rows = [[r[0], r[1], round(r[2], 2), round(r[3], 2)] for r in g.values()]
    elif n in ("stock", "low"):
        q = Item.query.filter_by(active=True)
        if a.get("supplier_id"): q = q.filter_by(supplier_id=a["supplier_id"])
        if a.get("kind"): q = q.filter_by(kind=a["kind"])
        if n == "low": q = q.filter(Item.qty <= Item.min_qty)
        cols = ["Código", "Item", "Tipo", "Fornecedor", "Qtd", "Mínimo", "Custo (R$)", "Valor em estoque (R$)"]
        rows = [[i.code, i.name, i.kind, i.supplier.name if i.supplier else "", i.qty, i.min_qty, i.cost, round(i.qty * (i.cost or 0), 2)] for i in q.order_by(Item.name)]
    elif n == "movements":
        q = rng(Movement.created_at, Movement.query.join(Item))
        if a.get("supplier_id"): q = q.filter(Item.supplier_id == a["supplier_id"])
        if a.get("kind"): q = q.filter(Item.kind == a["kind"])
        cols = ["Data", "Item", "Tipo", "Qtd", "Motivo", "Responsável"]
        rows = [[d8(m.created_at), f"{m.item.code} — {m.item.name}", {"in": "Entrada", "out": "Saída", "adjust": "Ajuste"}[m.kind], m.qty, m.reason, m.user] for m in q.order_by(Movement.id.desc())]
    elif n == "used":
        q = rng(Order.created_at, db.session.query(Item, db.func.sum(OrderPart.qty)).join(OrderPart).join(Order).filter(OrderPart.returned == False))
        if a.get("kind"): q = q.filter(Item.kind == a["kind"])
        if a.get("supplier_id"): q = q.filter(Item.supplier_id == a["supplier_id"])
        cols = ["Código", "Item", "Tipo", "Qtd usada", "Custo (R$)", "Venda (R$)"]
        rows = [[i.code, i.name, i.kind, int(s), round(s * (i.cost or 0), 2), round(s * (i.price or 0), 2)] for i, s in q.group_by(Item.id).order_by(db.func.sum(OrderPart.qty).desc())]
    else: abort(404, "Relatório inexistente")
    if a.get("csv"):
        b = io.StringIO(); w = csv.writer(b, delimiter=";"); w.writerow(cols); w.writerows(rows)
        return Response("\ufeff" + b.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment; filename=a4cell_{n}.csv"})
    return jsonify(cols=cols, rows=rows)

@app.get("/api/backup")
@need("admin")
def backup():
    uri = app.config["SQLALCHEMY_DATABASE_URI"]
    if not uri.startswith("sqlite:///"): abort(400, "Em PostgreSQL use pg_dump (veja README)")
    path = os.path.join(app.instance_path, uri.replace("sqlite:///", ""))
    if not os.path.exists(path): path = uri.replace("sqlite:///", "")
    return send_from_directory(os.path.dirname(os.path.abspath(path)), os.path.basename(path), as_attachment=True, download_name="a4cell-backup.db")

# ---------- inicialização ----------
def bootstrap():
    db.create_all()
    if not User.query.first():
        pw = os.getenv("ADMIN_PASS") or secrets.token_urlsafe(10)
        if not os.getenv("ADMIN_PASS"): print(f"[A4 CELL] Senha inicial gerada para o administrador: {pw}")
        db.session.add(User(username=os.getenv("ADMIN_USER", "jefferson").lower(), name=os.getenv("ADMIN_NAME", "Jefferson"), role="admin", pw=generate_password_hash(pw)))
        db.session.commit()
    if os.getenv("DEMO_DATA") == "1" and not Customer.query.first():
        dp = generate_password_hash(os.getenv("DEMO_PASS", "demo12345"))
        db.session.add_all([User(username="atendente", name="Atendente [DEMO]", role="atendente", pw=dp), User(username="tecnico", name="Técnico [DEMO]", role="tecnico", pw=dp)])
        s1 = Supplier(name="[DEMO] Fornecedor Alfa", contact="Contato Demo", phone="(00) 0000-0000"); db.session.add(s1)
        db.session.add_all([Customer(name="[DEMO] Cliente Um", phone="(00) 90000-0001"), Customer(name="[DEMO] Cliente Dois", phone="(00) 90000-0002")])
        db.session.flush()
        for kd, c, n, m, q, mn in [("tela", "T-DEMO-01", "[DEMO] Tela iPhone 11 OLED", "iPhone 11", 5, 2), ("tela", "T-DEMO-02", "[DEMO] Tela Galaxy A32 AMOLED", "Galaxy A32", 1, 2),
                                   ("peca", "P-DEMO-01", "[DEMO] Bateria iPhone 11", "iPhone 11", 8, 3), ("peca", "P-DEMO-02", "[DEMO] Conector de carga Android", "Universal", 10, 4)]:
            it = Item(kind=kd, code=c, name=n, model=m, qty=q, min_qty=mn, cost=50, price=120, supplier_id=s1.id, brand="Demo"); db.session.add(it)
        db.session.add(Order(customer_id=1, device_type="iPhone", brand="Apple", model="iPhone 11", defect="[DEMO] Tela quebrada", status="Recebido", labor=80))
        db.session.commit()

with app.app_context(): bootstrap()

if __name__ == "__main__": app.run(debug=os.getenv("FLASK_DEBUG") == "1", port=int(os.getenv("PORT", 5000)))
