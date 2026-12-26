-- Sorcerer Intelligence: secure default privileges and minimize internal snapshot grants.
-- Existing explicit table/function grants and RLS policies are intentionally preserved.

-- PostgreSQL grants EXECUTE to PUBLIC on new functions by default.
-- Remove that global default for functions created by postgres.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- New public-schema functions must receive explicit role grants.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  REVOKE EXECUTE ON FUNCTIONS FROM anon, authenticated, service_role;

-- New public tables and sequences must receive explicit grants.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  REVOKE ALL PRIVILEGES ON TABLES FROM anon, authenticated, service_role;

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  REVOKE ALL PRIVILEGES ON SEQUENCES FROM anon, authenticated, service_role;

-- Internal observation tables require SELECT/INSERT/UPDATE for idempotent backend writes,
-- but do not require DELETE, TRUNCATE, REFERENCES, TRIGGER, or MAINTAIN.
REVOKE DELETE, TRUNCATE, REFERENCES, TRIGGER, MAINTAIN
  ON TABLE public.emoji_discovery_observations, public.trade_reaction_snapshots
  FROM service_role;
