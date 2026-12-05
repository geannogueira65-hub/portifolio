# A4 CELL — Gestão Integrada
Flask + SQLAlchemy (SQLite em dev, PostgreSQL em produção) + SPA Bootstrap 5.

## Rodar localmente
    pip install -r requirements.txt
    ADMIN_PASS='SenhaForte123' DEMO_DATA=1 python app.py      # http://localhost:5000
Login: `jefferson` / senha de ADMIN_PASS. Com DEMO_DATA=1 também existem `atendente` e `tecnico` (senha `demo12345`, dados marcados [DEMO]).

## Publicar (Render/Railway/Heroku)
Procfile incluso (`gunicorn app:app`). Defina SECRET_KEY, ADMIN_USER, ADMIN_PASS, DATABASE_URL (PostgreSQL) e HTTPS=1. As tabelas e o admin inicial são criados no 1º start.

## Modelo de dados
User · Customer · Supplier · Item(kind peca|tela, qty, min_qty) · Movement(in/out/adjust) · Order · OrderPart · Audit.
Relações: Order→Customer/User(técnico); OrderPart→Order/Item; Movement→Item; Item→Supplier.

## Regras garantidas no backend
- Estoque só muda via `move()`: saída atômica (UPDATE condicional, nunca negativa) + registro em Movement + auditoria, na mesma transação da OS.
- Peça repetida na OS soma quantidade (sem linha duplicada); remover peça ou cancelar a OS devolve ao estoque (uma única vez).
- Permissões por perfil em cada rota (admin / atendente / técnico — técnico só vê e edita OS atribuídas), CSRF por header, senhas com hash, bloqueio após 5 logins falhos.
- Exclusão = inativação (histórico preservado). Peças e telas são controles independentes (`kind`).

## Backup
SQLite: botão em Configurações (`/api/backup`). PostgreSQL: `pg_dump $DATABASE_URL > backup.sql` (agende no provedor).

## Pendências
Campos/regras dos sistemas antigos (OS, Peças Fornecedor, Telas) precisam ser levantados com o Jefferson; não há integração automática com eles.
