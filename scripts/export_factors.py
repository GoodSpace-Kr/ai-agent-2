"""Write a point-in-time events.csv to stdout, retaining review and readiness metadata."""

import sys
from app.database import connection

with connection() as conn:
    with conn.cursor().copy(
        """COPY (
      SELECT o.ticker,o.event_id,o.available_at,a.stored_at AS scored_at,
             o.factor_id,o.factor_value,o.state
      FROM factor_api.observations o JOIN agent2.articles a ON a.batch_id=o.batch_id
      ORDER BY o.available_at,o.event_id,o.factor_id,o.ticker
      ) TO STDOUT WITH CSV HEADER"""
    ) as stream:
        for chunk in stream:
            sys.stdout.buffer.write(chunk)
