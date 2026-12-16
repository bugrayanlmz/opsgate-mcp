-- MCP server'ın bağlandığı salt okuma rolü.
-- Asıl savunma hattı budur: SQL doğrulayıcı atlatılsa bile bu rol veri değiştiremez.
-- Şifre bu dosyada değil, opsgate-setup tarafından ortam değişkeninden atanır.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mcp_reader') THEN
        CREATE ROLE mcp_reader LOGIN;
    END IF;
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA shop FROM mcp_reader;

GRANT USAGE ON SCHEMA shop TO mcp_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA shop TO mcp_reader;

-- T.C. kimlik no kolon düzeyinde kapalı: customers için yalnızca izinli kolonlar açılır.
REVOKE SELECT ON shop.customers FROM mcp_reader;
GRANT SELECT (id, full_name, email, phone, city, region, segment, created_at)
    ON shop.customers TO mcp_reader;

-- Oturum varsayılanları: her işlem salt okuma, sorgular sınırlı süre çalışır.
ALTER ROLE mcp_reader SET default_transaction_read_only = on;
ALTER ROLE mcp_reader SET statement_timeout = '10s';
ALTER ROLE mcp_reader SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE mcp_reader SET search_path = shop;
ALTER ROLE mcp_reader SET timezone = 'Europe/Istanbul';
ALTER ROLE mcp_reader CONNECTION LIMIT 20;
