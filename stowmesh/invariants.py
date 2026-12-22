"""Invariant checker (docs/data-model.md; Z13, Z15, Z31, Z35): portable SELECTs,
each must return 0 rows. Runs after every test module and in production every night; a finding = an alarm."""
from .core import CONTESTING_REPLAN, LOCAL_DOCS

S = "stowmesh"

_STATUS_ENTITIES = ("inbound_order", "inbound_line", "receipt_part", "outbound_order", "outbound_line", "allocation",
                    "parcel", "count_doc", "count_location", "task", "wave", "pick_run", "replan_request",
                    "shipment", "loan", "difference_batch")

CHECKS = {
    "1_stock_allocated": f"""
SELECT s.id FROM {S}.stock s
  LEFT JOIN (SELECT stock_id, SUM(qty - picked_qty - short_qty) AS open_qty
               FROM {S}.allocation WHERE status = 'open' GROUP BY stock_id) a ON a.stock_id = s.id
 WHERE s.allocated_qty <> COALESCE(a.open_qty, 0)""",
    # Z36: qty_short is undelivered on the line (not a sum of allocations)
    "2_line_sums": f"""
SELECT l.id FROM {S}.outbound_line l
  LEFT JOIN (SELECT outbound_line_id,
                    SUM(CASE WHEN status = 'open' THEN qty - picked_qty - short_qty ELSE 0 END) AS open_qty,
                    SUM(picked_qty) AS picked
               FROM {S}.allocation GROUP BY outbound_line_id) a ON a.outbound_line_id = l.id
 WHERE l.qty_allocated <> COALESCE(a.open_qty, 0) OR l.qty_picked <> COALESCE(a.picked, 0)""",
    "3_history_transition": f"""
SELECT h.id FROM {S}.status_history h
 WHERE NOT EXISTS (SELECT 1 FROM {S}.status_transition t
                    WHERE t.entity = h.entity AND t.from_status = COALESCE(h.from_status, '*')
                      AND t.to_status = h.to_status)""",
    **{f"3_last_status_{e}": f"""
SELECT x.id FROM {S}.{e} x
 WHERE x.status <> COALESCE((SELECT h.to_status FROM {S}.status_history h
                              WHERE h.id = (SELECT MAX(h2.id) FROM {S}.status_history h2
                                             WHERE h2.entity = '{e}' AND h2.entity_id = x.id)), '?')"""
       for e in _STATUS_ENTITIES},
    "4_cancelled_order_holds": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE (o.status IN ('cancelled', 'cancel_pending')
        AND EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.order_id = o.id AND a.status = 'open'))
    OR (o.status = 'cancelled'
        AND (EXISTS (SELECT 1 FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id
                      WHERE p.outbound_order_id = o.id AND s.qty > 0)
          OR EXISTS (SELECT 1 FROM {S}.stock s WHERE s.outbound_order_id = o.id AND s.qty > 0)
          OR EXISTS (SELECT 1 FROM {S}.outbound_line l WHERE l.order_id = o.id AND l.status <> 'cancelled')))""",
    # a shipped / cancelled order has no live parcel; one handed over to the ERP has no open parcel
    "4_finished_order_parcels": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE o.status IN ('confirmed', 'shipped', 'cancelled')
   AND (EXISTS (SELECT 1 FROM {S}.parcel p WHERE p.outbound_order_id = o.id
                  AND (p.status = 'open' OR (p.status = 'closed' AND o.status <> 'confirmed')))
     OR EXISTS (SELECT 1 FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id
                 WHERE s.outbound_order_id = o.id AND s.qty > 0
                   AND (p.status = 'open' OR (p.status = 'closed' AND o.status <> 'confirmed'))))""",
    "4_closed_parcel_not_empty": f"""
SELECT p.id FROM {S}.parcel p
 WHERE p.status IN ('shipped', 'cancelled')
   AND EXISTS (SELECT 1 FROM {S}.stock s WHERE s.parcel_id = p.id AND s.qty > 0)""",
    # 6 and 7: sums in one pass over movements (not a subquery per row) — in production millions of movements
    "6_stock_vs_movements": f"""
SELECT s.id FROM {S}.stock s
  LEFT JOIN (SELECT stock_to_id, SUM(qty) AS q FROM {S}.stock_movement
              WHERE stock_to_id IS NOT NULL GROUP BY stock_to_id) t ON t.stock_to_id = s.id
  LEFT JOIN (SELECT stock_from_id, SUM(qty) AS q FROM {S}.stock_movement
              WHERE stock_from_id IS NOT NULL GROUP BY stock_from_id) f ON f.stock_from_id = s.id
 WHERE s.qty <> COALESCE(t.q, 0) - COALESCE(f.q, 0)""",
    # Z15: received = receipt − receipt correction
    "7_received_vs_movements": f"""
SELECT l.id FROM {S}.inbound_line l
  LEFT JOIN (SELECT inbound_line_id, SUM(CASE WHEN kind = 'receipt' THEN qty ELSE -qty END) AS q
               FROM {S}.stock_movement
              WHERE inbound_line_id IS NOT NULL AND kind IN ('receipt', 'unreceive')
              GROUP BY inbound_line_id) m ON m.inbound_line_id = l.id
 WHERE l.qty_received <> COALESCE(m.q, 0)""",
    # Z13: a movement on a location/tag matches the stock row it points to
    "8_movement_stock_place": f"""
SELECT m.id FROM {S}.stock_movement m JOIN {S}.stock s ON s.id = m.stock_from_id
 WHERE (m.from_location_id IS NOT NULL AND (s.location_id IS NULL OR s.location_id <> m.from_location_id))
    OR (m.from_parcel_id IS NOT NULL AND (s.parcel_id IS NULL OR s.parcel_id <> m.from_parcel_id))
    OR s.warehouse_id <> m.warehouse_id
UNION ALL
SELECT m.id FROM {S}.stock_movement m JOIN {S}.stock s ON s.id = m.stock_to_id
 WHERE (m.to_location_id IS NOT NULL AND (s.location_id IS NULL OR s.location_id <> m.to_location_id))
    OR (m.to_parcel_id IS NOT NULL AND (s.parcel_id IS NULL OR s.parcel_id <> m.to_parcel_id))
    OR s.warehouse_id <> m.warehouse_id""",
    # Z31/E12: stock in a tag carries its item (the FK checks it only if tag_item_id is filled)
    "9_tag_stock_item": f"""
SELECT s.id FROM {S}.stock s JOIN {S}.location l ON l.id = s.location_id
 WHERE l.kind = 'tag' AND (s.tag_item_id IS NULL OR s.item_id <> l.tag_item_id)""",
    # Z35: a confirmed lot belongs to a confirmed part
    "10_lot_confirmed_part": f"""
SELECT lt.id FROM {S}.lot lt JOIN {S}.receipt_part p ON p.id = lt.receipt_part_id
 WHERE lt.erp_confirmed_at IS NOT NULL AND p.status <> 'confirmed'""",
    # Z15: the state of an order line matches the quantities. Q2: an order cancel_pending has its allocations released and the lines
    # wait for cancellation (when the goods from the parcels are returned) — those are not checked by state, only (S4) that they have nothing
    # allocated and picked does not exceed ordered.
    "12_line_status_qty": f"""
SELECT l.id FROM {S}.outbound_line l JOIN {S}.outbound_order o ON o.id = l.order_id
 WHERE (o.status <> 'cancel_pending' AND ((l.status = 'picked' AND (l.qty_picked + l.qty_short <> l.qty_ordered OR l.qty_allocated <> 0 OR l.qty_short <> 0))
    OR (l.status = 'allocated' AND l.qty_allocated + l.qty_picked + l.qty_short <> l.qty_ordered)
    OR (l.status = 'open' AND (l.qty_allocated <> 0 OR l.qty_picked <> 0))))
    OR (o.status = 'cancel_pending' AND (l.qty_allocated <> 0 OR l.qty_picked > l.qty_ordered))""",
    # K9: an order in picking still has something open (otherwise it should have gone to picked)
    "12_order_stuck_picking": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE o.status IN ('released', 'picking')
   AND NOT EXISTS (SELECT 1 FROM {S}.outbound_line l WHERE l.order_id = o.id
                     AND (l.status IN ('open', 'allocated') OR l.qty_allocated > 0))
   AND NOT EXISTS (SELECT 1 FROM {S}.replan_request r JOIN {S}.allocation a ON a.id = r.allocation_id
                    WHERE a.order_id = o.id AND r.status = 'open' AND a.status = 'open')""",
    # K26: an open replan request of an allocation that is no longer open (nobody processes it)
    "12_replan_closed_allocation": f"""
SELECT r.id FROM {S}.replan_request r JOIN {S}.allocation a ON a.id = r.allocation_id
 WHERE r.status = 'open' AND a.status <> 'open'""",
    # M5: a line of an open document with an unknown code (error) that already has an unambiguous binding — nobody remapped it
    **{f"12_error_line_mapped_{t}": f"""
SELECT l.id FROM {S}.{t}_line l JOIN {S}.{t}_order o ON o.id = l.order_id
 WHERE l.status = 'error' AND o.status IN ({states})
   AND (SELECT COUNT(*) FROM {S}.erp_item_ref r
         WHERE r.erp_system_id = o.erp_system_id AND r.erp_code = l.erp_item_code) = 1"""
       for t, states in (("inbound", "'expected', 'receiving', 'received'"), ("outbound", "'new', 'allocated', 'short'"))},
    # M24: a shipment belongs only to a released order (a returned wave releases it)
    "16_shipment_unreleased_order": f"""
SELECT o.id FROM {S}.outbound_order o
 WHERE o.shipment_id IS NOT NULL AND o.status IN ('new', 'allocated', 'short')""",
    # M24: issue = issue movements; a message stock.issued to the ERP exactly when the issue has an ERP system
    "18_issue_moves": f"""
SELECT i.id FROM {S}.stock_issue i
 WHERE NOT EXISTS (SELECT 1 FROM {S}.stock_movement m WHERE m.issue_id = i.id AND m.kind = 'issue')""",
    "18_issue_message": f"""
SELECT i.id FROM {S}.stock_issue i LEFT JOIN {S}.erp_system e ON e.id = i.erp_system_id
 WHERE CASE WHEN e.id IS NULL OR {LOCAL_DOCS} THEN 0 ELSE 1 END
    <> (SELECT COUNT(*) FROM {S}.outbox_message m
         WHERE m.aggregate_kind = 'stock_issue' AND m.aggregate_id = i.id AND m.message_type = 'stock.issued')""",
    # M1: every replan request has a processor (right after the step, otherwise the scheduler within 2 min) — one open
    # longer than 30 min means that nobody processes it (the order would silently hang)
    "12_replan_stale": {
        "postgresql": f"SELECT r.id FROM {S}.replan_request r WHERE r.status = 'open' "
                      "AND r.created_at < now() - interval '30 minutes'",
        "mssql": f"SELECT r.id FROM {S}.replan_request r WHERE r.status = 'open' "
                 "AND r.created_at < DATEADD(minute, -30, SYSDATETIMEOFFSET())",
        "mariadb": f"SELECT r.id FROM {S}.replan_request r WHERE r.status = 'open' "
                   "AND r.created_at < NOW(6) - INTERVAL 30 MINUTE"},
    # U1: an unreleased short order although its item lies free and allocatable for longer than 30 min — the re-allocation
    # after the step was lost and the scheduler (wave_tick) did not finish it. Lots with a use-by date are not checked
    # (minimum shelf life is a warehouse setting), nor places with an open write-off or "Not found".
    # Y14: stock released by closing a "Not found" check waits 30 min from the closing. A location reactivated
    # outside the domain (it has no change time) may be reported sooner — until the next scheduler tick.
    # Q1: an item with an open replan request waits for it (a hanging request is reported by 12_replan_stale).
    # S1: only a request that competes for the goods, and only the first 30 min of the order's short state — the scheduler processes them
    # before re-allocation regardless of age, so a steady stream of young requests does not hold the order longer.
    "12_short_refill_stale": {d: f"""
SELECT DISTINCT o.id FROM {S}.outbound_order o
  JOIN {S}.outbound_line l ON l.order_id = o.id AND l.status IN ('open', 'short')
  JOIN {S}.stock st ON st.item_id = l.item_id AND st.warehouse_id = o.warehouse_id
  JOIN {S}.lot lt ON lt.id = st.lot_id
  JOIN {S}.location_effective le ON le.id = st.location_id
 WHERE o.status = 'short' AND st.hold_code IS NULL AND st.qty > st.allocated_qty
   AND le.effective_kind IN ('storage', 'pick') AND le.is_active = 1
   AND (lt.receipt_part_id IS NULL OR lt.erp_confirmed_at IS NOT NULL) AND lt.best_before IS NULL
   AND NOT EXISTS (SELECT 1 FROM {S}.setting rs WHERE rs.warehouse_id = o.warehouse_id
                     AND rs.name = 'receipt_location' AND rs.value = le.effective_code)
   AND st.updated_at < {limit} AND (lt.erp_confirmed_at IS NULL OR lt.erp_confirmed_at < {limit})
   AND NOT EXISTS (SELECT 1 FROM {S}.stock_check sc WHERE sc.location_id = le.effective_id
                     AND sc.item_id = st.item_id AND sc.status = 'open' AND sc.reason = 'not_found')
   AND NOT EXISTS (SELECT 1 FROM {S}.stock_check sc WHERE sc.location_id = le.effective_id
                     AND sc.item_id = st.item_id AND sc.closed_at >= {limit})
   AND NOT (EXISTS (SELECT 1 FROM {S}.replan_request r WHERE r.warehouse_id = o.warehouse_id
                      AND r.item_id = st.item_id AND {CONTESTING_REPLAN})
            AND EXISTS (SELECT 1 FROM {S}.status_history h WHERE h.entity = 'outbound_order' AND h.entity_id = o.id
                          AND h.to_status = 'short' AND h.changed_at >= {limit}))"""
        for d, limit in (("postgresql", "now() - interval '30 minutes'"),
                         ("mssql", "DATEADD(minute, -30, SYSDATETIMEOFFSET())"),
                         ("mariadb", "NOW(6) - INTERVAL 30 MINUTE"))},
    # Z39: an open allocation belongs to a live task of its line; a live task has an open allocation
    "13_open_allocation_task": f"""
SELECT a.id FROM {S}.allocation a LEFT JOIN {S}.task t ON t.id = a.task_id
 WHERE a.status = 'open'
   AND (t.id IS NULL OR t.kind <> 'pick' OR t.outbound_line_id <> a.outbound_line_id
        OR t.status NOT IN ('open', 'assigned', 'in_progress'))""",
    "13_live_task_allocation": f"""
SELECT t.id FROM {S}.task t
 WHERE t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress')
   AND NOT EXISTS (SELECT 1 FROM {S}.allocation a WHERE a.task_id = t.id AND a.status = 'open')""",
    # K26: a pick task carries the item and order of its line
    "13_task_line_item": f"""
SELECT t.id FROM {S}.task t JOIN {S}.outbound_line l ON l.id = t.outbound_line_id
 WHERE t.kind = 'pick' AND (t.item_id IS NULL OR t.item_id <> l.item_id OR t.outbound_order_id <> l.order_id)""",
    "13_task_qty_done": f"""
SELECT t.id FROM {S}.task t
  LEFT JOIN (SELECT task_id, SUM(picked_qty) AS q FROM {S}.allocation
              WHERE task_id IS NOT NULL GROUP BY task_id) a ON a.task_id = t.id
 WHERE t.kind = 'pick' AND t.qty_done <> COALESCE(a.q, 0)""",
    # docs/behaviour.md 3.5: a live task of a released order is in a live run of its wave; a run is live while it has a live task;
    # a finished wave has no live run and no order in picking
    "14_released_task_run": f"""
SELECT t.id FROM {S}.task t JOIN {S}.outbound_order o ON o.id = t.outbound_order_id
 WHERE t.kind = 'pick' AND t.status IN ('open', 'assigned', 'in_progress') AND o.status IN ('released', 'picking')
   AND o.wave_id IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.id = t.pick_run_id AND r.wave_id = o.wave_id
                     AND r.status IN ('open', 'assigned', 'in_progress'))""",
    "14_run_live_tasks": f"""
SELECT r.id FROM {S}.pick_run r
 WHERE (r.status IN ('open', 'assigned', 'in_progress') AND NOT EXISTS (
          SELECT 1 FROM {S}.task t WHERE t.pick_run_id = r.id AND t.status IN ('open', 'assigned', 'in_progress')))
    OR (r.status IN ('done', 'cancelled') AND EXISTS (
          SELECT 1 FROM {S}.task t WHERE t.pick_run_id = r.id AND t.status IN ('open', 'assigned', 'in_progress')))""",
    "14_wave_finished": f"""
SELECT w.id FROM {S}.wave w
 WHERE w.status IN ('done', 'cancelled')
   AND (EXISTS (SELECT 1 FROM {S}.pick_run r WHERE r.wave_id = w.id AND r.status IN ('open', 'assigned', 'in_progress'))
     OR EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.wave_id = w.id AND o.status IN ('released', 'picking')))""",
    # docs/behaviour.md 3.5: a piece in a common parcel of a shipment carries the order of that shipment; in an own parcel it carries no order
    "15_shared_parcel_stock": f"""
SELECT s.id FROM {S}.stock s JOIN {S}.parcel p ON p.id = s.parcel_id
  LEFT JOIN {S}.outbound_order o ON o.id = s.outbound_order_id
 WHERE (p.shipment_id IS NULL AND s.outbound_order_id IS NOT NULL)
    OR (p.shipment_id IS NOT NULL AND (o.id IS NULL OR o.shipment_id IS NULL OR o.shipment_id <> p.shipment_id))""",
    # a shipment is open while it has a live order; a shipped one has at least one shipped and no live parcel;
    # an order of a shipment that leaves all at once is shipped only with it
    "15_shipment_state": f"""
SELECT sh.id FROM {S}.shipment sh
 WHERE (sh.status = 'open' AND NOT EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                             AND o.status NOT IN ('shipped', 'cancelled')))
    OR (sh.status <> 'open' AND EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                          AND o.status NOT IN ('shipped', 'cancelled')))
    OR (sh.status = 'shipped' AND NOT EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                                AND o.status = 'shipped'))
    OR (sh.status = 'cancelled' AND EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id
                                              AND o.status = 'shipped'))
    OR (sh.status <> 'open' AND EXISTS (SELECT 1 FROM {S}.parcel p WHERE p.shipment_id = sh.id
                                          AND p.status IN ('open', 'closed')))
    OR (sh.status <> 'shipped' AND sh.merge_level IN ('handling_unit', 'parcel')
        AND EXISTS (SELECT 1 FROM {S}.outbound_order o WHERE o.shipment_id = sh.id AND o.status = 'shipped'))""",
    # docs/behaviour.md 3.5: allocated goods on a cart belong to a live run with this cart (after it ends no allocated goods
    # stay on the cart); a cart has at most one live run
    "16_cart_allocated_run": f"""
SELECT a.id FROM {S}.allocation a
  JOIN {S}.stock s ON s.id = a.stock_id
  JOIN {S}.location_effective le ON le.id = s.location_id
  LEFT JOIN {S}.task t ON t.id = a.task_id
  LEFT JOIN {S}.pick_run r ON r.id = t.pick_run_id
 WHERE a.status = 'open' AND le.effective_kind = 'cart'
   AND (r.id IS NULL OR r.cart_location_id IS NULL OR r.cart_location_id <> le.effective_id
        OR r.status NOT IN ('open', 'assigned', 'in_progress'))""",
    # #2 A26 (replaces M24 after Z92 made a cart an ordinary place of a move): a cart with a live run holds only what the run
    # collected. start_run takes an empty cart and goods_target refuses every other movement onto it, so a row with free
    # goods (an order cancelled during collecting, a replan) is never more than the run brought onto it (and a count or
    # an unpick back onto the cart) minus what left the row since — goods brought there another way are an error.
    "15_cart_free_goods": f"""
SELECT s.id FROM {S}.stock s
  JOIN {S}.location_effective le ON le.id = s.location_id
  JOIN {S}.pick_run r ON r.cart_location_id = le.effective_id AND r.status IN ('open', 'assigned', 'in_progress')
 WHERE le.effective_kind = 'cart' AND s.parcel_id IS NULL AND s.qty > s.allocated_qty
   AND s.qty > COALESCE((SELECT SUM(m.qty) FROM {S}.stock_movement m
                          WHERE m.stock_to_id = s.id
                            AND (m.task_id IN (SELECT t.id FROM {S}.task t WHERE t.pick_run_id = r.id)
                                 OR (m.kind IN ('count', 'unpick') AND m.id > (
                                     SELECT MIN(f.id) FROM {S}.stock_movement f JOIN {S}.task ft ON ft.id = f.task_id
                                      WHERE f.stock_to_id = s.id AND ft.pick_run_id = r.id)))), 0)
             - COALESCE((SELECT SUM(m.qty) FROM {S}.stock_movement m
                          WHERE m.stock_from_id = s.id AND m.id > (
                                SELECT MIN(f.id) FROM {S}.stock_movement f JOIN {S}.task ft ON ft.id = f.task_id
                                 WHERE f.stock_to_id = s.id AND ft.pick_run_id = r.id)), 0)""",
    "16_cart_one_live_run": f"""
SELECT r.cart_location_id FROM {S}.pick_run r
 WHERE r.cart_location_id IS NOT NULL AND r.status IN ('open', 'assigned', 'in_progress')
 GROUP BY r.cart_location_id HAVING COUNT(*) > 1""",
    # Z63: an issue has movements; an issue of an owner with an ERP has exactly one message stock.issued, without an ERP none
    "17_issue_movements": f"""
SELECT i.id FROM {S}.stock_issue i
 WHERE NOT EXISTS (SELECT 1 FROM {S}.stock_movement m WHERE m.issue_id = i.id)""",
    "17_issue_message": f"""
SELECT i.id FROM {S}.stock_issue i
  LEFT JOIN (SELECT aggregate_id, COUNT(*) AS n FROM {S}.outbox_message
              WHERE aggregate_kind = 'stock_issue' AND message_type = 'stock.issued'
              GROUP BY aggregate_id) m ON m.aggregate_id = i.id
  LEFT JOIN {S}.erp_system e ON e.id = i.erp_system_id
 WHERE COALESCE(m.n, 0) <> CASE WHEN e.id IS NULL OR {LOCAL_DOCS} THEN 0 ELSE 1 END""",
    # Z70: a system with documents in Stowmesh (adapter none or doc_source wms) has no messages and its receiving does not wait for a confirmation
    "20_no_erp_outbox": f"""
SELECT m.id FROM {S}.outbox_message m JOIN {S}.erp_system e ON e.id = m.erp_system_id WHERE {LOCAL_DOCS}""",
    "20_no_erp_part_pending": f"""
SELECT p.id FROM {S}.receipt_part p JOIN {S}.inbound_order o ON o.id = p.order_id
  JOIN {S}.erp_system e ON e.id = o.erp_system_id
 WHERE {LOCAL_DOCS} AND p.status <> 'confirmed'""",
    # Z70: a receipt created in the warehouse (not a return) is only in a warehouse without an ERP and is closed at once
    "20_free_receipt": f"""
SELECT o.id FROM {S}.inbound_order o JOIN {S}.erp_system e ON e.id = o.erp_system_id
 WHERE o.origin = 'wms' AND o.kind = 'purchase' AND (NOT {LOCAL_DOCS} OR o.status <> 'closed')""",
    # Z72: a tag with a foreign code only from tag_import; an adopted code is not a location code or an item barcode
    "21_tag_import": {
        "postgresql": f"""
SELECT l.id FROM {S}.location l LEFT JOIN {S}.tag_import t ON t.code = l.code
 WHERE (l.kind = 'tag' AND l.code !~ '^TG[0-9]{{10}}$' AND t.code IS NULL) OR (l.kind <> 'tag' AND t.code IS NOT NULL)
UNION ALL
SELECT b.item_id FROM {S}.item_barcode b JOIN {S}.tag_import t ON t.code = b.barcode""",
        "mssql": f"""
SELECT l.id FROM {S}.location l LEFT JOIN {S}.tag_import t ON t.code = l.code
 WHERE (l.kind = 'tag' AND t.code IS NULL
        AND l.code NOT LIKE 'TG[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]' COLLATE Latin1_General_BIN2)
    OR (l.kind <> 'tag' AND t.code IS NOT NULL)
UNION ALL
SELECT b.item_id FROM {S}.item_barcode b JOIN {S}.tag_import t ON t.code = b.barcode""",
        "mariadb": f"""
SELECT l.id FROM {S}.location l LEFT JOIN {S}.tag_import t ON t.code = l.code
 WHERE (l.kind = 'tag' AND l.code NOT REGEXP '^TG[0-9]{{10}}$' AND t.code IS NULL) OR (l.kind <> 'tag' AND t.code IS NOT NULL)
UNION ALL
SELECT b.item_id FROM {S}.item_barcode b JOIN {S}.tag_import t ON t.code = b.barcode"""},
    # Z75: a learned barcode has no other item and the item belongs to a system with documents in Stowmesh
    "22_learned_barcode": f"""
SELECT b.item_id FROM {S}.item_barcode b
 WHERE b.learned_by IS NOT NULL
   AND (EXISTS (SELECT 1 FROM {S}.item_barcode o WHERE o.barcode = b.barcode AND o.item_id <> b.item_id)
        OR NOT EXISTS (SELECT 1 FROM {S}.erp_item_ref r JOIN {S}.erp_system e ON e.id = r.erp_system_id
                        WHERE r.item_id = b.item_id AND {LOCAL_DOCS}))""",
    # Z69: stock.adjusted only from a confirmed batch and at most one (a batch whose differences cancelled out has none);
    # a cancelled batch has no lines and a batch difference belongs to its warehouse and the ERP system of the item's owner
    "19_difference_batch_message": f"""
SELECT b.id FROM {S}.difference_batch b
  LEFT JOIN (SELECT aggregate_id, COUNT(*) AS n FROM {S}.outbox_message
              WHERE aggregate_kind = 'difference_batch' GROUP BY aggregate_id) m ON m.aggregate_id = b.id
 WHERE COALESCE(m.n, 0) > CASE WHEN b.status = 'confirmed' THEN 1 ELSE 0 END""",
    "19_difference_batch_lines": f"""
SELECT b.id FROM {S}.difference_batch b
  JOIN {S}.difference_batch_line bl ON bl.batch_id = b.id
  JOIN {S}.stock_difference d ON d.id = bl.stock_difference_id
  JOIN {S}.item it ON it.id = d.item_id
  LEFT JOIN {S}.erp_system e ON e.id = b.erp_system_id AND e.owner_id = it.owner_id
 WHERE b.status = 'cancelled' OR d.warehouse_id <> b.warehouse_id OR e.id IS NULL""",
    # Z64: stock on loan locations = unreturned from open loans (per warehouse and item)
    "18_loan_stock": f"""
SELECT d.item_id FROM
  (SELECT st.warehouse_id, st.item_id, st.qty AS q FROM {S}.stock st
     JOIN {S}.location x ON x.id = st.location_id
    WHERE x.kind = 'loan'
   UNION ALL
   SELECT warehouse_id, item_id, returned_qty + lost_qty - qty FROM {S}.loan WHERE status = 'open') d
 GROUP BY d.warehouse_id, d.item_id HAVING SUM(d.q) <> 0""",
    # Z64: to and from a loan location only lending, returning and loss (an issue with a loan)
    "18_loan_location_moves": f"""
SELECT m.id FROM {S}.stock_movement m JOIN {S}.location x ON x.id = m.to_location_id
 WHERE x.kind = 'loan' AND m.kind <> 'lend'
UNION ALL
SELECT m.id FROM {S}.stock_movement m JOIN {S}.location x ON x.id = m.from_location_id
 WHERE x.kind = 'loan' AND NOT (m.kind = 'lend_return' OR (m.kind = 'issue' AND m.loan_id IS NOT NULL))""",
    # Z64: lent, returned and lost of a loan = sums of its movements
    "18_loan_movements": f"""
SELECT l.id FROM {S}.loan l
  LEFT JOIN (SELECT loan_id, SUM(CASE WHEN kind = 'lend' THEN qty ELSE 0 END) AS lent,
                    SUM(CASE WHEN kind = 'lend_return' THEN qty ELSE 0 END) AS back,
                    SUM(CASE WHEN kind = 'issue' THEN qty ELSE 0 END) AS lost
               FROM {S}.stock_movement WHERE loan_id IS NOT NULL GROUP BY loan_id) m ON m.loan_id = l.id
 WHERE l.qty <> COALESCE(m.lent, 0) OR l.returned_qty <> COALESCE(m.back, 0) OR l.lost_qty <> COALESCE(m.lost, 0)""",
    # Z86, review v19 T14: processed new goods have a place, a receipt and its receipt movement of the item
    "23_new_goods_done_movement": f"""
SELECT g.id FROM {S}.new_goods g
 WHERE g.status = 'done' AND (g.location_id IS NULL OR g.receipt_id IS NULL OR NOT EXISTS (
   SELECT 1 FROM {S}.stock_movement m JOIN {S}.inbound_line l ON l.id = m.inbound_line_id
    WHERE l.order_id = g.receipt_id AND m.item_id = g.item_id AND m.kind = 'receipt'))""",
    # review v19 T11: the receipt location of a warehouse is its active location (renamed, removed or deactivated outside
    # Stowmesh = receiving would refuse goods without a scanned place)
    "24_receipt_location": {d: f"""
SELECT st.warehouse_id FROM {S}.setting st
 WHERE st.name = 'receipt_location' AND st.value <> ''
   AND NOT EXISTS (SELECT 1 FROM {S}.location l WHERE l.warehouse_id = st.warehouse_id AND l.code = st.value
                     AND l.kind NOT IN ('tag', 'cart', 'loan') AND l.is_active = {true})"""
        for d, true in (("postgresql", "true"), ("mssql", "1"), ("mariadb", "1"))},
    # Z32: a tag in a round belongs to the round of its parent in the same count
    "11_tag_round_parent": f"""
SELECT cl.id FROM {S}.count_location cl JOIN {S}.count_location p ON p.id = cl.parent_id
 WHERE p.count_id <> cl.count_id OR p.parent_id IS NOT NULL""",
}


def check(conn):
    """Returns {check name: [id, …]} only for violated invariants."""
    out = {}
    for name, sql in CHECKS.items():
        ids = conn.column(sql[conn.dialect] if isinstance(sql, dict) else sql)
        if ids:
            out[name] = ids
    return out
