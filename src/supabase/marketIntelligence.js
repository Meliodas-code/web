const SUPABASE_URL = (import.meta.env.VITE_SUPABASE_URL || "").replace(/\/$/, "");
const SUPABASE_ANON_KEY = import.meta.env.VITE_SUPABASE_ANON_KEY || "";

async function fetchPublicRows(table, query) {
  if (!SUPABASE_URL || !SUPABASE_ANON_KEY) {
    throw new Error("Supabase público no está configurado.");
  }
  const response = await fetch(
    `${SUPABASE_URL}/rest/v1/${encodeURIComponent(table)}?${query}`,
    {
      headers: {
        apikey: SUPABASE_ANON_KEY,
        Authorization: `Bearer ${SUPABASE_ANON_KEY}`,
        Accept: "application/json",
      },
    },
  );
  if (!response.ok) {
    throw new Error(`Supabase ${table}: ${response.status} ${(await response.text()).slice(0, 180)}`);
  }
  const rows = await response.json();
  if (!Array.isArray(rows)) throw new Error(`Respuesta inesperada de ${table}`);
  return rows;
}

/** Reads only rows made public by the active-prediction/recommendation RLS policies. */
export async function loadMarketIntelligence() {
  const now = encodeURIComponent(new Date().toISOString());
  const [predictions, recommendations, statistics] = await Promise.all([
    fetchPublicRows(
      "predictions",
      `select=unit_id,trend_direction,estimated_value,confidence_score,horizon_days,model_version,reasoning,sufficient_data,created_at,expires_at&is_active=eq.true&expires_at=gt.${now}&order=confidence_score.desc`,
    ),
    fetchPublicRows(
      "trade_recommendations",
      `select=unit_id,action,explanation,confidence,sufficient_data,model_version,created_at,expires_at&is_active=eq.true&or=(expires_at.is.null,expires_at.gt.${now})&order=confidence.desc`,
    ),
    fetchPublicRows(
      "market_statistics",
      "select=unit_id,volatility_score,liquidity_index,demand_supply_ratio,sufficient_data,calculation_date&order=calculation_date.desc&limit=1000",
    ),
  ]);
  return {
    predictions,
    recommendations,
    statistics,
    loadedAt: Date.now(),
    error: null,
  };
}
