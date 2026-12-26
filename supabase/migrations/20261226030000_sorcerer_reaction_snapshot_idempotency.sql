-- Make W/F/L snapshot writes idempotent for duplicate gateway delivery.
-- A second is the smallest useful bucket: only the latest full count in that
-- second can affect analytics, while captured_at preserves ordering within it.
alter table public.trade_reaction_snapshots
  add column if not exists captured_second_utc timestamp without time zone
  generated always as (date_trunc('second', captured_at at time zone 'UTC')) stored;

create unique index if not exists trade_reaction_snapshots_message_reaction_second_uidx
  on public.trade_reaction_snapshots(message_id, reaction_key, captured_second_utc);

grant select, insert, update on public.trade_reaction_snapshots to service_role;
grant usage, select on sequence public.trade_reaction_snapshots_id_seq to service_role;

create or replace function public.si_save_reaction_snapshot(
    p_message_id text,
    p_channel_id text,
    p_reaction_key text,
    p_reaction_count integer,
    p_captured_at timestamptz
)
returns jsonb
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
    v_source_channel text;
    v_is_deleted boolean;
    v_snapshot_id bigint;
begin
    if p_message_id is null or p_channel_id is null
       or p_reaction_key not in ('W','F','L')
       or p_reaction_count is null or p_reaction_count < 0
       or p_captured_at is null then
        raise exception 'Invalid W/F/L snapshot payload' using errcode = '22023';
    end if;

    select channel_id, is_deleted
      into v_source_channel, v_is_deleted
    from public.discord_messages
    where message_id = p_message_id
    for key share;

    if not found then
        return jsonb_build_object('status', 'SOURCE_NOT_READY');
    end if;
    if v_source_channel <> p_channel_id then
        raise exception 'Reaction channel does not match source message channel'
          using errcode = '22023';
    end if;
    if v_is_deleted then
        return jsonb_build_object('status', 'SOURCE_DELETED');
    end if;

    insert into public.trade_reaction_snapshots (
        message_id, channel_id, reaction_key, reaction_count, captured_at
    ) values (
        p_message_id, p_channel_id, p_reaction_key, p_reaction_count, p_captured_at
    )
    on conflict (message_id, reaction_key, captured_second_utc)
    do update set
        reaction_count = excluded.reaction_count,
        captured_at = excluded.captured_at
    where excluded.captured_at >= public.trade_reaction_snapshots.captured_at
    returning id into v_snapshot_id;

    if v_snapshot_id is null then
        return jsonb_build_object('status', 'STALE');
    end if;
    return jsonb_build_object('status', 'SAVED', 'snapshot_id', v_snapshot_id);
end;
$$;

revoke all on function public.si_save_reaction_snapshot(text, text, text, integer, timestamptz)
  from public, anon, authenticated;
grant execute on function public.si_save_reaction_snapshot(text, text, text, integer, timestamptz)
  to service_role;
