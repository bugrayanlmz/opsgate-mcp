-- Read-only role the MCP server connects as.
-- This is the primary line of defense: even if the SQL guard is bypassed, this role cannot modify data.
-- The password is not in this file; opsgate-setup sets it from an environment variable.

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

-- The national ID (tckn) is hidden at column level: only the allowed customers columns are granted.
REVOKE SELECT ON shop.customers FROM mcp_reader;
GRANT SELECT (id, full_name, email, phone, city, region, segment, created_at)
    ON shop.customers TO mcp_reader;

-- Session defaults: every transaction is read-only and queries run under a time limit.
ALTER ROLE mcp_reader SET default_transaction_read_only = on;
ALTER ROLE mcp_reader SET statement_timeout = '10s';
ALTER ROLE mcp_reader SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE mcp_reader SET search_path = shop;
ALTER ROLE mcp_reader SET timezone = 'Europe/Istanbul';
ALTER ROLE mcp_reader CONNECTION LIMIT 20;
