#!/usr/bin/env bash
# يعمل مرة واحدة عند إنشاء القاعدة. أودو يأخذ مستخدمًا عاديًا يملك قاعدته فقط، وليس مدير PostgreSQL.
psql -v ON_ERROR_STOP=1 -v password="$(cat /secrets/odoo_password)" -U postgres -d postgres <<'SQL'
CREATE ROLE odoo LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD :'password';
CREATE DATABASE trade OWNER odoo TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C';
REVOKE CONNECT, TEMPORARY ON DATABASE trade FROM PUBLIC;
\connect trade
SET ROLE odoo;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
