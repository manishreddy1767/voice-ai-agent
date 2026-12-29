-- Visits starting tomorrow in India, independent of the database session timezone.
WITH day AS (
    SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata')::date + 1 AS tomorrow
)
SELECT t.id AS technician_id, t.name AS technician, v.id AS visit_id,
       v.appliance, v.issue, v.status AS visit_status,
       s.starts_at AT TIME ZONE 'Asia/Kolkata' AS start_ist,
       s.ends_at AT TIME ZONE 'Asia/Kolkata' AS end_ist
FROM final_schedule AS s
JOIN technicians AS t ON t.id = s.technician_id
JOIN visits AS v ON v.id = s.visit_id
CROSS JOIN day
WHERE s.status IN ('scheduled', 'in_progress')
  AND v.status NOT IN ('cancelled', 'completed')
  AND s.starts_at >= (day.tomorrow::timestamp AT TIME ZONE 'Asia/Kolkata')
  AND s.starts_at < ((day.tomorrow + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')
ORDER BY t.name, t.id, s.starts_at, v.id;
