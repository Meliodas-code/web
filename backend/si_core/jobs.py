from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

from supabase import create_client

from .repository import SupabaseRepository
from .worker import evaluate_due_predictions, run_daily_analytics


def main() -> None:
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not url or not key:
        raise SystemExit("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be configured as private environment secrets.")

    client = create_client(url, key)
    repository = SupabaseRepository(client)
    evaluated = evaluate_due_predictions(repository)
    published = run_daily_analytics(repository)
    print({"prediction_evaluation": evaluated, "daily_publication": published})
    if int(evaluated.get("failed", 0)) > 0:
        raise SystemExit("Prediction evaluation completed partially; pending rows remain retryable.")
    if int(published.get("units_failed", 0)) > 0:
        raise SystemExit("Daily analytics completed partially; failed units must be retried on the next run.")


if __name__ == "__main__":
    main()
