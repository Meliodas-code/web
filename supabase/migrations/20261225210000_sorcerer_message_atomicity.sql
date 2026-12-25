-- Sorcerer Intelligence: serialize Discord message revisions and parser writes.
-- Functions run as invoker and are executable only by the trusted backend role.

create or replace function public.si_save_discord_message(p_event jsonb)
returns jsonb
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
    v_row public.discord_messages%rowtype;
    v_rows integer;
    v_incoming_edited timestamptz;
    v_message_id text;
    v_content text;
begin
    if jsonb_typeof(p_event) <> 'object' then
        raise exception 'p_event must be a JSON object';
    end if;

    v_message_id := nullif(btrim(p_event->>'message_id'), '');
    if v_message_id is null then
        raise exception 'message_id is required';
    end if;

    if nullif(btrim(p_event->>'channel_id'), '') is null
       or nullif(btrim(p_event->>'author_discord_id'), '') is null
       or nullif(p_event->>'discord_created_at', '') is null then
        raise exception 'channel_id, author_discord_id and discord_created_at are required';
    end if;

    v_content := coalesce(p_event->>'content_current', '');
    v_incoming_edited := nullif(p_event->>'discord_edited_at', '')::timestamptz;

    insert into public.discord_messages (
        message_id, guild_id, channel_id, author_discord_id, author_name,
        content_original, content_current, discord_created_at, discord_edited_at,
        last_received_at, message_type, parser_status
    )
    values (
        v_message_id, nullif(p_event->>'guild_id', ''),
        p_event->>'channel_id', p_event->>'author_discord_id',
        coalesce(p_event->>'author_name', ''),
        coalesce(p_event->>'content_original', v_content), v_content,
        (p_event->>'discord_created_at')::timestamptz, v_incoming_edited,
        now(), coalesce(p_event->>'message_type', 'UNKNOWN'), 'PENDING'
    )
    on conflict (message_id) do nothing;

    get diagnostics v_rows = row_count;

    select * into v_row
    from public.discord_messages
    where message_id = v_message_id
    for update;

    if not found then
        raise exception 'Could not lock Discord message %', v_message_id;
    end if;

    if v_rows > 0 then
        return jsonb_build_object('status', 'INSERTED', 'message', to_jsonb(v_row));
    end if;

    if v_row.is_deleted then
        return jsonb_build_object('status', 'IGNORED_DELETED', 'message', to_jsonb(v_row));
    end if;

    if v_row.content_current is distinct from v_content
       and v_row.discord_edited_at is not null
       and (v_incoming_edited is null or v_incoming_edited <= v_row.discord_edited_at) then
        update public.discord_messages
        set last_received_at = now()
        where message_id = v_message_id
        returning * into v_row;
        return jsonb_build_object('status', 'STALE', 'message', to_jsonb(v_row));
    end if;

    if v_row.content_current is distinct from v_content then
        insert into public.message_revisions (
            message_id, revision_number, content_text, discord_edited_at
        )
        values (
            v_message_id, v_row.edit_count + 1,
            v_row.content_current, v_incoming_edited
        );

        update public.discord_messages
        set content_current = v_content,
            discord_edited_at = coalesce(v_incoming_edited, v_row.discord_edited_at),
            content_original = coalesce(nullif(v_row.content_original, ''), p_event->>'content_original', v_content),
            edit_count = v_row.edit_count + 1,
            parser_status = 'PENDING',
            last_received_at = now()
        where message_id = v_message_id
        returning * into v_row;

        return jsonb_build_object('status', 'UPDATED', 'message', to_jsonb(v_row));
    end if;

    update public.discord_messages
    set discord_edited_at = coalesce(v_incoming_edited, v_row.discord_edited_at),
        last_received_at = now()
    where message_id = v_message_id
    returning * into v_row;

    return jsonb_build_object('status', 'UNCHANGED', 'message', to_jsonb(v_row));
end;
$$;

create or replace function public.si_persist_message_parse(
    p_message_id text,
    p_expected_edit_count integer,
    p_message_type text,
    p_parser_status text,
    p_confidence numeric,
    p_parser_version text,
    p_trade_payload jsonb
)
returns jsonb
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
    v_message public.discord_messages%rowtype;
    v_trade_id bigint;
begin
    if p_message_id is null or p_expected_edit_count is null then
        raise exception 'message_id and expected edit count are required';
    end if;
    if p_parser_status not in ('PROCESSED', 'REVIEW') then
        raise exception 'Unsupported parser status';
    end if;
    if p_message_type is null or p_parser_version is null or jsonb_typeof(p_trade_payload) <> 'object' then
        raise exception 'Parser output is incomplete';
    end if;

    select * into v_message
    from public.discord_messages
    where message_id = p_message_id
    for update;

    if not found then
        raise exception 'Discord message % was not found', p_message_id;
    end if;
    if v_message.is_deleted then
        return jsonb_build_object('status', 'IGNORED_DELETED', 'edit_count', v_message.edit_count);
    end if;
    if v_message.edit_count <> p_expected_edit_count then
        return jsonb_build_object('status', 'STALE', 'edit_count', v_message.edit_count);
    end if;

    update public.discord_messages
    set message_type = p_message_type,
        parser_status = p_parser_status,
        parser_confidence = p_confidence,
        parser_version = p_parser_version
    where message_id = p_message_id;

    update public.trades_log
    set is_current_version = false
    where discord_message_id = p_message_id
      and is_current_version = true;

    select id into v_trade_id
    from public.trades_log
    where discord_message_id = p_message_id
      and parser_version = p_parser_version
    limit 1;

    if v_trade_id is null then
        insert into public.trades_log (
            discord_message_id, trade_type, offered_items, requested_items,
            confidence_score, parser_version, is_current_version,
            confirmation_message_ids, confirmed_by_discord_ids, confirmation_note
        )
        values (
            p_message_id,
            p_trade_payload->>'trade_type',
            coalesce(p_trade_payload->'offered_items', '[]'::jsonb),
            coalesce(p_trade_payload->'requested_items', '[]'::jsonb),
            nullif(p_trade_payload->>'confidence_score', '')::numeric,
            p_parser_version, true,
            array(select jsonb_array_elements_text(coalesce(p_trade_payload->'confirmation_message_ids', '[]'::jsonb))),
            array(select jsonb_array_elements_text(coalesce(p_trade_payload->'confirmed_by_discord_ids', '[]'::jsonb))),
            p_trade_payload->>'confirmation_note'
        );
    else
        update public.trades_log
        set trade_type = p_trade_payload->>'trade_type',
            offered_items = coalesce(p_trade_payload->'offered_items', '[]'::jsonb),
            requested_items = coalesce(p_trade_payload->'requested_items', '[]'::jsonb),
            confidence_score = nullif(p_trade_payload->>'confidence_score', '')::numeric,
            is_current_version = true,
            confirmation_message_ids = array(select jsonb_array_elements_text(coalesce(p_trade_payload->'confirmation_message_ids', '[]'::jsonb))),
            confirmed_by_discord_ids = array(select jsonb_array_elements_text(coalesce(p_trade_payload->'confirmed_by_discord_ids', '[]'::jsonb))),
            confirmation_note = p_trade_payload->>'confirmation_note'
        where id = v_trade_id;
    end if;

    return jsonb_build_object('status', 'PERSISTED', 'edit_count', v_message.edit_count);
end;
$$;

revoke all on function public.si_save_discord_message(jsonb) from public;
revoke all on function public.si_save_discord_message(jsonb) from anon, authenticated;
grant execute on function public.si_save_discord_message(jsonb) to service_role;

revoke all on function public.si_persist_message_parse(text, integer, text, text, numeric, text, jsonb) from public;
revoke all on function public.si_persist_message_parse(text, integer, text, text, numeric, text, jsonb) from anon, authenticated;
grant execute on function public.si_persist_message_parse(text, integer, text, text, numeric, text, jsonb) to service_role;
