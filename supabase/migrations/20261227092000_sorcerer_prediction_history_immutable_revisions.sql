-- Atomic publication of one unit's daily analytics.
-- SECURITY INVOKER: RLS and table grants remain the authority boundary.
create or replace function public.si_publish_unit_analytics(
    p_unit_id bigint,
    p_calculation_date date,
    p_market_history jsonb,
    p_market_statistics jsonb,
    p_prediction jsonb,
    p_prediction_history jsonb,
    p_recommendation jsonb
)
returns jsonb
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
    v_unit_id bigint;
    v_prediction_id bigint;
    v_prediction_created_at timestamptz;
    v_history_id bigint;
    v_history_revision integer;
    v_history_baseline integer;
    v_history_action text := 'UNCHANGED';
    v_recommendation_id bigint;
    v_day_start timestamptz := p_calculation_date::timestamp at time zone 'UTC';
    v_day_end timestamptz := (p_calculation_date + 1)::timestamp at time zone 'UTC';
begin
    if p_unit_id is null or p_calculation_date is null then
        raise exception 'unit_id and calculation_date are required' using errcode = '22023';
    end if;
    if jsonb_typeof(p_market_history) <> 'object'
       or jsonb_typeof(p_market_statistics) <> 'object'
       or jsonb_typeof(p_prediction) <> 'object'
       or jsonb_typeof(p_prediction_history) <> 'object'
       or jsonb_typeof(p_recommendation) <> 'object' then
        raise exception 'All analytics payloads must be JSON objects' using errcode = '22023';
    end if;

    -- Serialize concurrent publishers for this unit without modifying units.valor.
    select id into v_unit_id
    from public.units
    where id = p_unit_id
    for update;
    if v_unit_id is null then
        raise exception 'Unknown unit_id %', p_unit_id using errcode = '23503';
    end if;

    insert into public.market_history (
        unit_id, period_start, period_end, granularity, total_offers,
        total_lookings_for, unique_users_active, confirmed_trades,
        avg_confidence_score, sufficient_data, formula_version
    ) values (
        p_unit_id,
        (p_market_history->>'period_start')::date,
        (p_market_history->>'period_end')::date,
        coalesce(p_market_history->>'granularity', 'DAILY'),
        coalesce((p_market_history->>'total_offers')::integer, 0),
        coalesce((p_market_history->>'total_lookings_for')::integer, 0),
        coalesce((p_market_history->>'unique_users_active')::integer, 0),
        coalesce((p_market_history->>'confirmed_trades')::integer, 0),
        nullif(p_market_history->>'avg_confidence_score', '')::numeric,
        coalesce((p_market_history->>'sufficient_data')::boolean, false),
        coalesce(p_market_history->>'formula_version', '8.1')
    )
    on conflict (unit_id, period_start, granularity) do update set
        period_end = excluded.period_end,
        total_offers = excluded.total_offers,
        total_lookings_for = excluded.total_lookings_for,
        unique_users_active = excluded.unique_users_active,
        confirmed_trades = excluded.confirmed_trades,
        avg_confidence_score = excluded.avg_confidence_score,
        sufficient_data = excluded.sufficient_data,
        formula_version = excluded.formula_version;

    insert into public.market_statistics (
        unit_id, calculation_date, volatility_score, liquidity_index,
        demand_supply_ratio, sufficient_data, formula_version
    ) values (
        p_unit_id,
        p_calculation_date,
        nullif(p_market_statistics->>'volatility_score', '')::numeric,
        nullif(p_market_statistics->>'liquidity_index', '')::numeric,
        nullif(p_market_statistics->>'demand_supply_ratio', '')::numeric,
        coalesce((p_market_statistics->>'sufficient_data')::boolean, false),
        coalesce(p_market_statistics->>'formula_version', '8.1')
    )
    on conflict (unit_id, calculation_date) do update set
        volatility_score = excluded.volatility_score,
        liquidity_index = excluded.liquidity_index,
        demand_supply_ratio = excluded.demand_supply_ratio,
        sufficient_data = excluded.sufficient_data,
        formula_version = excluded.formula_version,
        updated_at = now();

    -- Locate this day's forecast before deactivating any older active forecast.
    select id, created_at
      into v_prediction_id, v_prediction_created_at
    from public.predictions
    where unit_id = p_unit_id
      and model_version = p_prediction->>'model_version'
      and created_at >= v_day_start
      and created_at < v_day_end
    order by created_at desc, id desc
    limit 1
    for update;

    update public.predictions
       set is_active = false
     where unit_id = p_unit_id
       and is_active = true
       and (v_prediction_id is null or id <> v_prediction_id);

    if v_prediction_id is null then
        insert into public.predictions (
            unit_id, trend_direction, estimated_value, confidence_score,
            horizon_days, model_version, reasoning, sufficient_data,
            is_active, expires_at
        ) values (
            p_unit_id,
            p_prediction->>'trend_direction',
            (p_prediction->>'estimated_value')::integer,
            (p_prediction->>'confidence_score')::numeric,
            (p_prediction->>'horizon_days')::integer,
            p_prediction->>'model_version',
            coalesce(p_prediction->>'reasoning', ''),
            coalesce((p_prediction->>'sufficient_data')::boolean, false),
            true,
            now() + ((p_prediction->>'horizon_days')::integer * interval '1 day')
        )
        returning id, created_at into v_prediction_id, v_prediction_created_at;
    else
        update public.predictions set
            trend_direction = p_prediction->>'trend_direction',
            estimated_value = (p_prediction->>'estimated_value')::integer,
            confidence_score = (p_prediction->>'confidence_score')::numeric,
            horizon_days = (p_prediction->>'horizon_days')::integer,
            reasoning = coalesce(p_prediction->>'reasoning', ''),
            sufficient_data = coalesce((p_prediction->>'sufficient_data')::boolean, false),
            is_active = true,
            expires_at = v_prediction_created_at
                + ((p_prediction->>'horizon_days')::integer * interval '1 day')
        where id = v_prediction_id;
    end if;

    -- Keep exactly one pending evaluation for this prediction. Re-running the
    -- same payload is a no-op; a changed forecast revises that pending row.
    select id, evaluation_revision, official_value_at_issue
      into v_history_id, v_history_revision, v_history_baseline
    from public.prediction_history
    where prediction_id = v_prediction_id
      and evaluation_status = 'PENDING'
    order by evaluation_revision desc, id desc
    limit 1
    for update;

    if v_history_id is not null then
        if exists (
            select 1 from public.prediction_history h
            where h.id = v_history_id
              and h.predicted_value = (p_prediction_history->>'predicted_value')::integer
              and h.predicted_trend = p_prediction_history->>'predicted_trend'
              and h.horizon_days = (p_prediction_history->>'horizon_days')::integer
              and h.model_version = p_prediction_history->>'model_version'
              and h.unit_name_snapshot = p_prediction_history->>'unit_name_snapshot'
        ) then
            v_history_action := 'UNCHANGED';
        else
            -- Preserve the immutable old snapshot, close it as superseded, and append a new revision.
            update public.prediction_history
               set evaluation_status = 'NOT_EVALUABLE',
                   evaluation_date = now(),
                   evaluation_notes = 'Sustituida por una revisión posterior de la misma predicción antes de su vencimiento; no se puntúa esta versión.'
             where id = v_history_id;

            select coalesce(max(evaluation_revision), 0) + 1
              into v_history_revision
            from public.prediction_history
            where prediction_id = v_prediction_id;

            insert into public.prediction_history (
                prediction_id, unit_id, unit_name_snapshot, predicted_trend,
                predicted_value, official_value_at_issue, horizon_days,
                model_version, issued_at, evaluation_status, evaluation_revision
            ) values (
                v_prediction_id, p_unit_id,
                p_prediction_history->>'unit_name_snapshot',
                p_prediction_history->>'predicted_trend',
                (p_prediction_history->>'predicted_value')::integer,
                v_history_baseline,
                (p_prediction_history->>'horizon_days')::integer,
                p_prediction_history->>'model_version',
                v_prediction_created_at,
                'PENDING',
                v_history_revision
            );
            v_history_action := 'REVISED';
        end if;
    else
        select coalesce(max(evaluation_revision), 0) + 1
          into v_history_revision
        from public.prediction_history
        where prediction_id = v_prediction_id;

        -- If a prior revision exists, keep its original baseline; otherwise this is first publication.
        select official_value_at_issue
          into v_history_baseline
        from public.prediction_history
        where prediction_id = v_prediction_id
        order by evaluation_revision desc, id desc
        limit 1;

        v_history_baseline := coalesce(
            v_history_baseline,
            (p_prediction_history->>'official_value_at_issue')::integer
        );

        insert into public.prediction_history (
            prediction_id, unit_id, unit_name_snapshot, predicted_trend,
            predicted_value, official_value_at_issue, horizon_days,
            model_version, issued_at, evaluation_status, evaluation_revision
        ) values (
            v_prediction_id, p_unit_id,
            p_prediction_history->>'unit_name_snapshot',
            p_prediction_history->>'predicted_trend',
            (p_prediction_history->>'predicted_value')::integer,
            v_history_baseline,
            (p_prediction_history->>'horizon_days')::integer,
            p_prediction_history->>'model_version',
            v_prediction_created_at,
            'PENDING',
            v_history_revision
        );
        v_history_action := 'INSERTED';
    end if;

    select id into v_recommendation_id
    from public.trade_recommendations
    where unit_id = p_unit_id
      and model_version = p_recommendation->>'model_version'
      and created_at >= v_day_start
      and created_at < v_day_end
    order by created_at desc, id desc
    limit 1
    for update;

    update public.trade_recommendations
       set is_active = false
     where unit_id = p_unit_id
       and is_active = true
       and (v_recommendation_id is null or id <> v_recommendation_id);

    if v_recommendation_id is null then
        insert into public.trade_recommendations (
            unit_id, action, explanation, confidence, sufficient_data,
            model_version, is_active, expires_at
        ) values (
            p_unit_id,
            p_recommendation->>'action',
            p_recommendation->>'explanation',
            nullif(p_recommendation->>'confidence', '')::numeric,
            coalesce((p_recommendation->>'sufficient_data')::boolean, false),
            p_recommendation->>'model_version',
            true,
            v_prediction_created_at + ((p_prediction->>'horizon_days')::integer * interval '1 day')
        );
    else
        update public.trade_recommendations set
            action = p_recommendation->>'action',
            explanation = p_recommendation->>'explanation',
            confidence = nullif(p_recommendation->>'confidence', '')::numeric,
            sufficient_data = coalesce((p_recommendation->>'sufficient_data')::boolean, false),
            is_active = true,
            expires_at = v_prediction_created_at + ((p_prediction->>'horizon_days')::integer * interval '1 day')
        where id = v_recommendation_id;
    end if;

    return jsonb_build_object(
        'status', 'PUBLISHED',
        'unit_id', p_unit_id,
        'prediction_id', v_prediction_id,
        'history_action', v_history_action
    );
end;
$$;

revoke all on function public.si_publish_unit_analytics(bigint, date, jsonb, jsonb, jsonb, jsonb, jsonb) from public, anon, authenticated;
grant execute on function public.si_publish_unit_analytics(bigint, date, jsonb, jsonb, jsonb, jsonb, jsonb) to service_role;
