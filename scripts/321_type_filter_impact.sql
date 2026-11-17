\echo === read-only guard (must print on) ===
SHOW default_transaction_read_only;

\echo
\echo === 1. scale: how many clients move at all ===
WITH ranked AS (
  SELECT fs.user_id, fs.level,
         ROW_NUMBER() OVER (PARTITION BY fs.user_id
           ORDER BY fs.created_at DESC NULLS LAST, fs.financial_status_id DESC) AS rn,
         COUNT(*) OVER (PARTITION BY fs.user_id) AS row_count
  FROM financial_status fs
  JOIN users u ON u.user_id = fs.user_id
  WHERE u.primary_user_id IS NULL
), newest AS (
  SELECT user_id, level AS newest_level, row_count FROM ranked WHERE rn = 1
)
SELECT (SELECT COUNT(*) FROM newest)                        AS clients_with_a_row,
       (SELECT COUNT(*) FROM newest WHERE row_count > 1)    AS clients_multi_row,
       (SELECT COUNT(DISTINCT r.user_id) FROM ranked r
          JOIN newest n ON n.user_id = r.user_id
         WHERE r.level IS DISTINCT FROM n.newest_level)     AS clients_who_move;

\echo
\echo === 2. per Type filter: before, after, and who drops out ===
WITH ranked AS (
  SELECT fs.user_id, fs.level,
         ROW_NUMBER() OVER (PARTITION BY fs.user_id
           ORDER BY fs.created_at DESC NULLS LAST, fs.financial_status_id DESC) AS rn
  FROM financial_status fs
  JOIN users u ON u.user_id = fs.user_id
  WHERE u.primary_user_id IS NULL
), newest AS (
  SELECT user_id, level AS newest_level FROM ranked WHERE rn = 1
), lv AS (
  SELECT DISTINCT level FROM ranked WHERE level IS NOT NULL
)
SELECT lv.level,
       (SELECT COUNT(DISTINCT r.user_id) FROM ranked r
         WHERE r.level = lv.level)                      AS before_any_row,
       (SELECT COUNT(*) FROM newest n
         WHERE n.newest_level = lv.level)               AS after_newest_row,
       (SELECT COUNT(DISTINCT r.user_id) FROM ranked r
          JOIN newest n ON n.user_id = r.user_id
         WHERE r.level = lv.level
           AND n.newest_level IS DISTINCT FROM lv.level) AS drops_out
FROM lv ORDER BY lv.level;

\echo
\echo === 3. the shape of the change: which level pairs ===
WITH ranked AS (
  SELECT fs.user_id, fs.level,
         ROW_NUMBER() OVER (PARTITION BY fs.user_id
           ORDER BY fs.created_at DESC NULLS LAST, fs.financial_status_id DESC) AS rn
  FROM financial_status fs
  JOIN users u ON u.user_id = fs.user_id
  WHERE u.primary_user_id IS NULL
), newest AS (
  SELECT user_id, level AS newest_level FROM ranked WHERE rn = 1
)
SELECT r.level AS superseded_level, n.newest_level, COUNT(DISTINCT r.user_id) AS clients
FROM ranked r JOIN newest n ON n.user_id = r.user_id
WHERE r.level IS DISTINCT FROM n.newest_level
GROUP BY 1, 2 ORDER BY clients DESC LIMIT 20;
