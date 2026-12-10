-- ПРОЕКТ МИГРАЦИИ. Не выполнять на production без проверки и согласования сроков хранения.
-- Новые таблицы изолированы. Старые support_* не изменяются. UUID выдаёт сервер.
BEGIN;
CREATE TABLE IF NOT EXISTS support_kb_revision (
  revision text PRIMARY KEY, status text NOT NULL CHECK(status IN ('draft','published','retired')),
  content_sha256 text NOT NULL, imported_at timestamptz NOT NULL DEFAULT now(), published_at timestamptz
);
CREATE UNIQUE INDEX IF NOT EXISTS support_kb_one_published ON support_kb_revision((status)) WHERE status='published';
CREATE TABLE IF NOT EXISTS support_kb_article (
  revision text NOT NULL REFERENCES support_kb_revision(revision), slug text NOT NULL,
  category text NOT NULL, title text NOT NULL, content jsonb NOT NULL,
  PRIMARY KEY(revision,slug)
);
CREATE TABLE IF NOT EXISTS support_case_v2 (
  id uuid PRIMARY KEY, owner_kind text NOT NULL CHECK(owner_kind IN ('account','guest')),
  owner_key text NOT NULL, guest_secret_hash text, status text NOT NULL DEFAULT 'active' CHECK(status IN ('active','closed')),
  created_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz,
  CHECK((owner_kind='guest' AND guest_secret_hash IS NOT NULL) OR (owner_kind='account' AND guest_secret_hash IS NULL))
);
CREATE INDEX IF NOT EXISTS support_case_v2_owner_idx ON support_case_v2(owner_kind,owner_key,created_at DESC);
CREATE TABLE IF NOT EXISTS support_case_message_v2 (
  id bigserial PRIMARY KEY, case_id uuid NOT NULL REFERENCES support_case_v2(id),
  client_message_id uuid NOT NULL, role text NOT NULL CHECK(role IN ('user','operator','system')),
  body text, attachment_key text, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE(case_id,client_message_id), CHECK(body IS NOT NULL OR attachment_key IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS support_case_msg_v2_cursor ON support_case_message_v2(case_id,id DESC);
CREATE TABLE IF NOT EXISTS support_delivery_outbox_v2 (
  id bigserial PRIMARY KEY, message_id bigint NOT NULL REFERENCES support_case_message_v2(id),
  target text NOT NULL CHECK(target IN ('telegram','client')),
  status text NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','processing','delivered','failed','unknown')),
  attempt_count integer NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL DEFAULT now(),
  lease_until timestamptz, external_id text, delivered_at timestamptz,
  UNIQUE(message_id,target)
);
CREATE INDEX IF NOT EXISTS support_outbox_v2_due ON support_delivery_outbox_v2(status,next_attempt_at);
COMMIT;
-- Rollback по умолчанию: отключить флаги, оставить данные, не DROP. Деструктивный откат только после проверенной копии и отдельного разрешения.
