-- Sorcerer Intelligence: database-level payload consistency guards.
-- Additive only: no table drops, data rewrites, or changes to units.valor.

CREATE OR REPLACE FUNCTION public.si_validate_trade_payload_shape()
RETURNS trigger
LANGUAGE plpgsql
SET search_path TO 'pg_catalog', 'public'
AS $function$
DECLARE
  v_item jsonb;
  v_items jsonb;
BEGIN
  IF NEW.trade_type NOT IN ('OFFER', 'LOOKING_FOR', 'AGREEMENT', 'TRADE_CONFIRMED') THEN
    RAISE EXCEPTION 'Unsupported trade_type: %', NEW.trade_type USING ERRCODE = '22023';
  END IF;

  IF jsonb_typeof(NEW.offered_items) <> 'array'
     OR jsonb_typeof(NEW.requested_items) <> 'array' THEN
    RAISE EXCEPTION 'offered_items and requested_items must be JSON arrays' USING ERRCODE = '22023';
  END IF;

  IF NEW.confidence_score IS NOT NULL
     AND (NEW.confidence_score < 0 OR NEW.confidence_score > 1) THEN
    RAISE EXCEPTION 'confidence_score must be between 0 and 1' USING ERRCODE = '22023';
  END IF;

  FOREACH v_items IN ARRAY ARRAY[NEW.offered_items, NEW.requested_items]
  LOOP
    FOR v_item IN SELECT value FROM jsonb_array_elements(v_items)
    LOOP
      IF jsonb_typeof(v_item) <> 'object'
         OR coalesce(v_item->>'unit_id', '') !~ '^[1-9][0-9]*$'
         OR jsonb_typeof(coalesce(v_item->'traits', '[]'::jsonb)) <> 'array' THEN
        RAISE EXCEPTION 'Each trade item must contain a positive unit_id and a traits array' USING ERRCODE = '22023';
      END IF;

      IF NOT EXISTS (
        SELECT 1 FROM public.units u
        WHERE u.id = CASE
          WHEN coalesce(v_item->>'unit_id', '') ~ '^[1-9][0-9]*$'
          THEN (v_item->>'unit_id')::bigint
          ELSE NULL
        END
      ) THEN
        RAISE EXCEPTION 'Trade item references an unknown unit_id: %', v_item->>'unit_id' USING ERRCODE = '23503';
      END IF;

      IF EXISTS (
        SELECT 1
        FROM jsonb_array_elements(
          CASE WHEN jsonb_typeof(v_item->'traits') = 'array'
               THEN v_item->'traits' ELSE '[]'::jsonb END
        ) AS trait(value)
        WHERE jsonb_typeof(trait.value) <> 'string'
      ) THEN
        RAISE EXCEPTION 'Every trade item trait must be a string' USING ERRCODE = '22023';
      END IF;

      IF v_item ? 'name' AND jsonb_typeof(v_item->'name') <> 'string' THEN
        RAISE EXCEPTION 'Trade item name must be a string when supplied' USING ERRCODE = '22023';
      END IF;
    END LOOP;
  END LOOP;

  RETURN NEW;
END
$function$;

DROP TRIGGER IF EXISTS si_trade_payload_shape_guard ON public.trades_log;
CREATE TRIGGER si_trade_payload_shape_guard
BEFORE INSERT OR UPDATE OF trade_type, offered_items, requested_items, confidence_score
ON public.trades_log
FOR EACH ROW EXECUTE FUNCTION public.si_validate_trade_payload_shape();

CREATE OR REPLACE FUNCTION public.si_guard_prediction_history_consistency()
RETURNS trigger
LANGUAGE plpgsql
SET search_path TO 'pg_catalog', 'public'
AS $function$
DECLARE
  v_prediction public.predictions%rowtype;
BEGIN
  IF NEW.prediction_id IS NULL THEN
    RETURN NEW;
  END IF;

  SELECT * INTO v_prediction
  FROM public.predictions
  WHERE id = NEW.prediction_id
  FOR KEY SHARE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'prediction_history references an unknown prediction_id' USING ERRCODE = '23503';
  END IF;

  IF NEW.unit_id IS DISTINCT FROM v_prediction.unit_id
     OR NEW.model_version IS DISTINCT FROM v_prediction.model_version
     OR NEW.predicted_trend IS DISTINCT FROM v_prediction.trend_direction
     OR NEW.predicted_value IS DISTINCT FROM v_prediction.estimated_value
     OR NEW.horizon_days IS DISTINCT FROM v_prediction.horizon_days
     OR NEW.issued_at IS DISTINCT FROM v_prediction.created_at THEN
    RAISE EXCEPTION 'prediction_history snapshot does not match its canonical prediction' USING ERRCODE = '23514';
  END IF;

  RETURN NEW;
END
$function$;

DROP TRIGGER IF EXISTS si_prediction_history_consistency_guard ON public.prediction_history;
CREATE TRIGGER si_prediction_history_consistency_guard
BEFORE INSERT OR UPDATE OF prediction_id, unit_id, model_version, predicted_trend,
  predicted_value, horizon_days, issued_at
ON public.prediction_history
FOR EACH ROW EXECUTE FUNCTION public.si_guard_prediction_history_consistency();

CREATE OR REPLACE FUNCTION public.si_guard_recommendation_consistency()
RETURNS trigger
LANGUAGE plpgsql
SET search_path TO 'pg_catalog', 'public'
AS $function$
DECLARE
  v_prediction public.predictions%rowtype;
BEGIN
  IF NOT NEW.is_active THEN
    RETURN NEW;
  END IF;

  SELECT * INTO v_prediction
  FROM public.predictions
  WHERE unit_id = NEW.unit_id
    AND model_version = NEW.model_version
    AND is_active = true
  ORDER BY created_at DESC, id DESC
  LIMIT 1
  FOR KEY SHARE;

  IF NOT FOUND THEN
    RAISE EXCEPTION 'An active recommendation requires an active prediction with the same unit and model version' USING ERRCODE = '23514';
  END IF;

  IF NEW.sufficient_data IS DISTINCT FROM v_prediction.sufficient_data
     OR NEW.expires_at IS DISTINCT FROM v_prediction.expires_at THEN
    RAISE EXCEPTION 'Recommendation confidence-data flag or expiry does not match its prediction' USING ERRCODE = '23514';
  END IF;

  RETURN NEW;
END
$function$;

DROP TRIGGER IF EXISTS si_recommendation_consistency_guard ON public.trade_recommendations;
CREATE TRIGGER si_recommendation_consistency_guard
BEFORE INSERT OR UPDATE OF unit_id, model_version, sufficient_data, is_active, expires_at
ON public.trade_recommendations
FOR EACH ROW EXECUTE FUNCTION public.si_guard_recommendation_consistency();

REVOKE ALL ON FUNCTION public.si_validate_trade_payload_shape() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.si_guard_prediction_history_consistency() FROM PUBLIC, anon, authenticated, service_role;
REVOKE ALL ON FUNCTION public.si_guard_recommendation_consistency() FROM PUBLIC, anon, authenticated, service_role;

 
CREATE OR REPLACE FUNCTION public.si_guard_discord_message_identity()
RETURNS trigger
LANGUAGE plpgsql
SET search_path TO 'pg_catalog', 'public'
AS $function$
BEGIN
  IF coalesce(NEW.message_id, '') !~ '^[0-9]+$'
     OR coalesce(NEW.guild_id, '') !~ '^[0-9]+$'
     OR coalesce(NEW.channel_id, '') !~ '^[0-9]+$'
     OR coalesce(NEW.author_discord_id, '') !~ '^[0-9]+$' THEN
    RAISE EXCEPTION 'Discord message, guild, channel and author IDs must be numeric snowflakes'
      USING ERRCODE = '22023';
  END IF;

  IF NEW.discord_edited_at IS NOT NULL
     AND NEW.discord_edited_at < NEW.discord_created_at THEN
    RAISE EXCEPTION 'discord_edited_at cannot precede discord_created_at'
      USING ERRCODE = '22023';
  END IF;

  IF TG_OP = 'UPDATE' AND (
       NEW.message_id IS DISTINCT FROM OLD.message_id
       OR NEW.guild_id IS DISTINCT FROM OLD.guild_id
       OR NEW.channel_id IS DISTINCT FROM OLD.channel_id
       OR NEW.author_discord_id IS DISTINCT FROM OLD.author_discord_id
       OR NEW.discord_created_at IS DISTINCT FROM OLD.discord_created_at
  ) THEN
    RAISE EXCEPTION 'Discord message identity fields are immutable'
      USING ERRCODE = '23514';
  END IF;

  RETURN NEW;
END
$function$;

DROP TRIGGER IF EXISTS si_discord_message_identity_guard ON public.discord_messages;
CREATE TRIGGER si_discord_message_identity_guard
BEFORE INSERT OR UPDATE OF message_id, guild_id, channel_id, author_discord_id, discord_created_at, discord_edited_at
ON public.discord_messages
FOR EACH ROW EXECUTE FUNCTION public.si_guard_discord_message_identity();

REVOKE ALL ON FUNCTION public.si_guard_discord_message_identity() FROM PUBLIC, anon, authenticated, service_role;

 
CREATE OR REPLACE FUNCTION public.si_save_discord_message(p_event jsonb)
RETURNS jsonb
LANGUAGE plpgsql
SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
    v_row public.discord_messages%rowtype;
    v_rows integer;
    v_incoming_edited timestamptz;
    v_created_at timestamptz;
    v_message_id text;
    v_guild_id text;
    v_channel_id text;
    v_author_id text;
    v_content text;
BEGIN
    IF jsonb_typeof(p_event) <> 'object' THEN
        RAISE EXCEPTION 'p_event must be a JSON object' USING ERRCODE = '22023';
    END IF;

    v_message_id := nullif(btrim(p_event->>'message_id'), '');
    v_guild_id := nullif(btrim(p_event->>'guild_id'), '');
    v_channel_id := nullif(btrim(p_event->>'channel_id'), '');
    v_author_id := nullif(btrim(p_event->>'author_discord_id'), '');

    IF v_message_id IS NULL OR v_guild_id IS NULL
       OR v_channel_id IS NULL OR v_author_id IS NULL THEN
        RAISE EXCEPTION 'message_id, guild_id, channel_id and author_discord_id are required'
          USING ERRCODE = '22023';
    END IF;

    IF v_message_id !~ '^[0-9]+$' OR v_guild_id !~ '^[0-9]+$'
       OR v_channel_id !~ '^[0-9]+$' OR v_author_id !~ '^[0-9]+$' THEN
        RAISE EXCEPTION 'Discord IDs must be numeric snowflakes' USING ERRCODE = '22023';
    END IF;

    IF jsonb_typeof(p_event->'content_current') <> 'string'
       OR jsonb_typeof(p_event->'content_original') <> 'string' THEN
        RAISE EXCEPTION 'content_current and content_original must be strings' USING ERRCODE = '22023';
    END IF;

    IF p_event ? 'author_name'
       AND jsonb_typeof(p_event->'author_name') NOT IN ('string', 'null') THEN
        RAISE EXCEPTION 'author_name must be a string when supplied' USING ERRCODE = '22023';
    END IF;

    IF nullif(p_event->>'discord_created_at', '') IS NULL THEN
        RAISE EXCEPTION 'discord_created_at is required' USING ERRCODE = '22023';
    END IF;

    v_created_at := (p_event->>'discord_created_at')::timestamptz;
    v_content := p_event->>'content_current';
    v_incoming_edited := nullif(p_event->>'discord_edited_at', '')::timestamptz;

    IF v_incoming_edited IS NOT NULL AND v_incoming_edited < v_created_at THEN
        RAISE EXCEPTION 'discord_edited_at cannot precede discord_created_at' USING ERRCODE = '22023';
    END IF;

    INSERT INTO public.discord_messages (
        message_id, guild_id, channel_id, author_discord_id, author_name,
        content_original, content_current, discord_created_at, discord_edited_at,
        last_received_at, message_type, parser_status
    )
    VALUES (
        v_message_id, v_guild_id, v_channel_id, v_author_id,
        coalesce(p_event->>'author_name', ''),
        p_event->>'content_original', v_content, v_created_at, v_incoming_edited,
        now(), 'UNKNOWN', 'PENDING'
    )
    ON CONFLICT (message_id) DO NOTHING;

    GET DIAGNOSTICS v_rows = ROW_COUNT;

    SELECT * INTO v_row
    FROM public.discord_messages
    WHERE message_id = v_message_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Could not lock Discord message %', v_message_id;
    END IF;

    IF v_rows > 0 THEN
        RETURN jsonb_build_object('status', 'INSERTED', 'message', to_jsonb(v_row));
    END IF;

    IF v_row.guild_id IS DISTINCT FROM v_guild_id
       OR v_row.channel_id IS DISTINCT FROM v_channel_id
       OR v_row.author_discord_id IS DISTINCT FROM v_author_id
       OR v_row.discord_created_at IS DISTINCT FROM v_created_at THEN
        RAISE EXCEPTION 'Discord message identity does not match the stored message'
          USING ERRCODE = '23514';
    END IF;

    IF v_row.is_deleted THEN
        RETURN jsonb_build_object('status', 'IGNORED_DELETED', 'message', to_jsonb(v_row));
    END IF;

    IF v_row.content_current IS DISTINCT FROM v_content
       AND v_row.discord_edited_at IS NOT NULL
       AND (v_incoming_edited IS NULL OR v_incoming_edited <= v_row.discord_edited_at) THEN
        UPDATE public.discord_messages
        SET last_received_at = now()
        WHERE message_id = v_message_id
        RETURNING * INTO v_row;
        RETURN jsonb_build_object('status', 'STALE', 'message', to_jsonb(v_row));
    END IF;

    IF v_row.content_current IS DISTINCT FROM v_content THEN
        INSERT INTO public.message_revisions (
            message_id, revision_number, content_text, discord_edited_at
        )
        VALUES (
            v_message_id, v_row.edit_count + 1,
            v_row.content_current, v_incoming_edited
        );

        UPDATE public.discord_messages
        SET content_current = v_content,
            discord_edited_at = coalesce(v_incoming_edited, v_row.discord_edited_at),
            content_original = coalesce(nullif(v_row.content_original, ''), p_event->>'content_original', v_content),
            edit_count = v_row.edit_count + 1,
            parser_status = 'PENDING',
            last_received_at = now()
        WHERE message_id = v_message_id
        RETURNING * INTO v_row;

        RETURN jsonb_build_object('status', 'UPDATED', 'message', to_jsonb(v_row));
    END IF;

    UPDATE public.discord_messages
    SET discord_edited_at = greatest(v_incoming_edited, v_row.discord_edited_at),
        last_received_at = now()
    WHERE message_id = v_message_id
    RETURNING * INTO v_row;

    RETURN jsonb_build_object('status', 'UNCHANGED', 'message', to_jsonb(v_row));
END;
$function$;
