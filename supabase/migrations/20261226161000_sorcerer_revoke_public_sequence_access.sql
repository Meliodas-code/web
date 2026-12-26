-- Remove legacy public API access to all existing public-schema sequences.
-- Keep service_role USAGE/SELECT so backend inserts can use identity/serial values,
-- but remove direct sequence UPDATE privileges.
REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public
  FROM anon, authenticated;

REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA public
  FROM service_role;
