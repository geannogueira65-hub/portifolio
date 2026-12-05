import os; os.environ.update(DATABASE_URL="sqlite:///:memory:", ADMIN_PASS="SenhaForte123")
from app import app
c=app.test_client(); r=c.post("/api/login",json={"username":"jefferson","password":"SenhaForte123"}); H={"X-CSRF":r.json["csrf"]}
P=lambda u,j: c.post("/api/"+u,json=j,headers=H)
cu=P("customers",{"name":"Cli","phone":"1"}).json; assert P("customers",{"name":"Cli","phone":"1"}).status_code==400
t=P("items",{"kind":"tela","code":"T1","name":"Tela X","qty":3,"min_qty":2,"price":100}).json
pc=P("items",{"kind":"peca","code":"P1","name":"Bat","qty":1,"price":50}).json
assert P("items",{"kind":"tela","code":"T1","name":"dup"}).status_code==400
o=P("orders",{"customer_id":cu["id"],"defect":"tela","labor":80}).json
assert P(f"orders/{o['id']}/parts",{"item_id":t["id"],"qty":2}).status_code==200
assert P(f"orders/{o['id']}/parts",{"item_id":t["id"],"qty":2}).status_code==400   # estoque insuficiente
assert c.get(f"/api/orders/{o['id']}").json["order"]["total"]==280
assert c.put(f"/api/orders/{o['id']}",json={"status":"Cancelado"},headers=H).status_code==200
assert [i for i in c.get("/api/items").json["rows"] if i["code"]=="T1"][0]["qty"]==3   # devolveu
assert c.post("/api/items/1/move",json={"kind":"out","qty":1}).status_code==403       # sem CSRF
assert len(c.get("/api/reports/stock").json["rows"])==2 and c.get("/api/reports/orders?csv=1").status_code==200
d=c.get("/api/dashboard").json; assert d["total_orders"]==1 and d["low_count"]==0
P("users",{"username":"tec","name":"Tec","role":"tecnico","password":"12345678"})
c2=app.test_client(); r=c2.post("/api/login",json={"username":"tec","password":"12345678"}); 
assert c2.get("/api/users").status_code==403 and c2.get("/api/reports/stock").status_code==403
print("OK — todos os fluxos validados")
