import 'dart:convert';
import 'dart:io';

import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:stowmesh_scanner/api.dart';
import 'package:stowmesh_scanner/kept_docs.dart';
import 'package:stowmesh_scanner/session.dart';
import 'package:stowmesh_scanner/warehouse_codes.dart';

import 'scan_rule.dart';

const deviceToken = 'dev-token';

/// Minimal fake of the server: device token, one user (jano / 1234) with the picker role, one order to pick.
/// Commands remember their step id like the real server: the same step again returns the stored answer.
/// Refusals are in Slovak on purpose: the real server answers a Slovak reader in Slovak (Accept-Language,
/// stowmesh/locale/sk.py), and the app shows such a message as it is (errorText, legacy language sk).
class FakeServer {
  String? session;
  bool loggedOut = false;
  bool deviceRevoked = false; // a new connection code was issued: the old device token no longer works
  /// field sessions: stock by location_id and pick rows by order_id are filtered exactly like the server
  bool strictFilters = false;
  Map<String, Object?>? appOffer; // GET /v1/app/latest ({version, sha256, size}); null = no update offered
  List<int> apk = utf8.encode('PK new app');
  String? installation; // Z107: the number of the server's installation (null = a server before it)
  bool toldSettled = true; // capability review 419: a drop may say told_settled (false = an older server)
  bool stepItem = true; // v22 A5: a step may say its item (false = a server before it: an unknown field)
  List<String> userRoles = ['picker'];
  int? idleMinutes; // the server's idle limit sent at login (null = an older server without it)
  String? userLang = 'sk';
  Map<String, dynamic> prefs = {}; // the person's own settings (PUT /v1/auth/me/prefs)
  List<Map<String, dynamic>> receiptLocations = []; // Z92: setting receipt_location of the warehouses
  List<String> tagPatterns = []; // Z93: setting foreign_tag_pattern (labels printed outside Stowmesh)
  Map<String, int>? offline; // B2: limits of the queue of the scanner (null = a server before it: online only)
  List<int>? warehouseIds; // the warehouses of the person (GET /v1/auth/me; null = not said)
  String? batchMove = 'items'; // B4: setting batch_move of the warehouses (GET /v1/auth/me; null = a server before it)
  List<String>? syncCodes; // B2: the codes of the warehouse GET /v1/sync/codes answers (null = a server before it)
  final syncAsked = <List<int>>[]; // the parts each GET /v1/sync/codes asked ([] = the hashes)
  int syncStepsAsked = 0; // calls of GET /v1/sync/steps
  final officeSettled = <String>{}; // step ids the office settled (Z104): final, never written
  static const _locationColumns = ['location_id', 'warehouse_id', 'code', 'kind', 'parent_id', 'parent_code',
      'tag_item_id', 'walk_seq', 'is_active', 'tag_sku', 'tag_item_name', 'tag_uom'];
  static const _itemColumns = ['item_id', 'owner_id', 'sku', 'name', 'uom', 'tag_tracked', 'is_active'];
  bool down = false; // B2: no network at all — every request fails before it reaches the server
  bool commandsDown = false; // B2: only the commands get no answer (the queue waits), the lists load
  bool nextCommandLate = false; // the next command gets no answer and comes to the server only after its next GET /v1/sync/steps
  bool lateHeld = false; // the late command comes only with [lateArrives]
  http.Request? _late;

  /// The command the device stopped waiting for comes to the server now.
  Future<void> lateArrives() async {
    final late = _late!;
    _late = null;
    await _handle(late);
  }

  bool answersLost = false; // B2: flaky Wi-Fi — the commands reach the server and are written, every answer is lost
  List<String>? putawayCodes; // B2: the codes of the put away lists (GET /v1/work/putaway → codes)
  List<String>? countCodes; // B2: the codes of a place to count (GET /v1/work/count/{id} → codes)
  bool prefsDown = false; // saving the settings fails
  final calls = <String>[];
  final logins = <Map<String, dynamic>>[]; // bodies of POST /v1/auth/login
  bool? uiEvents; // the server records the app use (null = an older server without the record)
  final uiBatches = <Map<String, dynamic>>[];
  final commands = <Map<String, dynamic>>[]; // bodies of POST /v1/commands/*, with 'command'
  /// Late copies: a command the app stopped waiting for (16 s > 15 s) and sent again, which came only after the step was
  /// written by the second one. The server answers it as any repeated step, nobody waits for that answer and nothing is
  /// written — it is not in [commands], or a simulator takes it for a step of the move it came in (receive seed 749360).
  final lateCopies = <Map<String, dynamic>>[];
  final _lastSent = <String, http.Request>{}; // step id -> its last request sent
  final _steps = <String, Map<String, dynamic>>{};
  Map<String, Map<String, dynamic>> get stepResults => _steps; // step id -> the answer the server wrote
  final parcels = <String, Map<String, Object?>>{};
  final customers = <Object?, String>{}; // order id -> whom it goes to (GET /v1/parcels says it, V-B7)
  final newGoods = <Map<String, dynamic>>[]; // the new goods queue (Z86)
  bool ownMasterData = false; // a warehouse without an ERP: goods not on a receipt are received at once (Z90)
  final parcelChecks = <Map<String, dynamic>>[]; // checks the office gave (GET /v1/work/parcel-checks, V-C1)
  final history = <Map<String, dynamic>>[]; // GET /v1/work/my-history rows (18.12.)
  Map<String, String>? lastHistoryQuery;
  final parcelStock = <int, Map<int, num>>{}; // parcel id -> item id -> pieces in it (finish_parcel_check)
  bool parcelCheckBlock = false; // the warehouse stops packing a parcel with a difference
  bool replanFirstPick = false; // first pick waits for a replan (202)
  bool expireFirstPick = false; // the goods at the place of the first pick are expired: replanned to B-05-01
  bool loseNextAnswer = false; // the next command is done, but its answer is lost (Wi-Fi)
  int? proxyNextAnswer; // the next command is done, but the proxy answers with this status (502/504)
  String proxyBody = '<html>Gateway error</html>'; // what the proxy sends then (e.g. '' with 200, review v17 V6)
  String? loseNextGet; // the next GET whose path starts with this is answered, but the answer is lost (Wi-Fi)
  bool loseNextRequest = false; // the next command is lost on the way: the server never sees it
  (int, String)? failNext; // the next request gets this status and raw body (e.g. 500 with an HTML page)
  (String, String, String)? refuseNext; // (command, code, message): the next such command is refused (409)
  final unreachable = <String>{}; // GETs of these paths never reach the server (no Wi-Fi at the shelf)
  List<String>? pickCodes; // `codes` of the pick rows (B2)
  List<String>? inboundCodes; // `codes` of a receipt (B2): the scanner asks them ahead with /v1/scan/batch
  final acceptedSteps = <String>{}; // step ids the server wrote
  final writtenAfter = <String, int>{}; // step id -> lists of the ramp delivered ([ramps]) before it was written
  final rowsMade = <int, String>{}; // stock id -> the move that made the row
  Set<String> silentCommands = {'putaway', 'tag_move'}; // the steps [silenceNext] is about
  bool? silenceNext; // the next of them gets no answer, however often it is sent (true = the server writes it all the same)
  final everSilent = <String>{}; // … also after the server was repaired
  final silentSteps = <String, bool>{}; // step ids without an answer (review v21 A7); cleared = the server was repaired
  String? lastRefusal; // message of the last refused command
  Duration latency = Duration.zero; // slow Wi-Fi: every answer comes this late (set after the login)
  Duration commandAnswerDelay = Duration.zero; // a command is written at once, its answer comes this late
  Map<String, Object?>? askAfterPick = {'question': 'empty', 'location_id': 101, 'item_id': 40};
  int picks = 0;
  int userId = 5; // the logged-in person: jano (5) or fero (6)

  /// Where each item lies (item id -> location ids). A pick from a place without the item is refused like on the
  /// real server (insufficient_stock); null = every place is accepted.
  Map<int, Set<int>>? itemPlaces;
  int refused = 0; // commands the server refused (4xx)
  final pickedQty = <int, num>{}; // task id -> quantity picked
  int placesDone = 0; // pick rows picked whole or "not found" (the server's places.done)
  List<String> userCommands = [
    'pick',
    'pick_later',
    'pick_short',
    'putaway',
    'mark_full',
    'tag_move',
    'tag_return',
    'open_parcel',
    'close_parcel',
    'reopen_parcel',
  ];
  bool runWaiting = true; // take_next_run gives run 12 made of [pickRows]
  bool runTaken = false;
  Map<String, String> lastPickQuery = {};
  List<Map<String, Object?>>? orderRows; // /work/pick/orders answered as given (parts, help: V-D2, V-D5)
  final docNos = <Object?, Object?>{}; // order id -> its number, remembered from the list for a picked document
  List<Map<String, Object?>>? partsLeft; // /work/pick 'parts' of the order (V-D4)

  bool batchRun = false; // run 12 is a batch: collect [pickRows] onto the cart, then sort into parcels
  String? cartCode;
  final onCart = <Map<String, Object?>>[]; // collected rows still to sort

  bool get _runLive => pickRows.isNotEmpty || onCart.isNotEmpty;

  bool mergeRun = false; // run 12 collects a part of an order that is merged at EXPED (107)
  bool cartDropped = false;

  /// Orders waiting at the merge place EXPED with their parts (cart, ready); a merged order leaves the list.
  List<Map<String, Object?>> mergeOrders = [];

  List<Map<String, Object?>> _mergeRows() => [
    for (final o in mergeOrders) {...o, 'ready': (o['parts'] as List).every((p) => (p as Map)['ready'] == true)},
  ];

  http.Response _merge(Map<String, dynamic> b) {
    final o = mergeOrders.firstWhere((x) => x['order_id'] == b['order_id']);
    final missing = [
      for (final p in o['parts'] as List)
        if ((p as Map)['ready'] != true) p['run_id'],
    ];
    if (missing.isNotEmpty) {
      return _json(409, {
        'error': 'parts_missing',
        'message': 'Niektorá časť výdajky ešte nie je na mieste spojenia',
        'data': {'runs': missing},
      });
    }
    final p = parcels.values.where((x) => x['parcel_id'] == b['parcel_id']).firstOrNull;
    if (p == null || p['status'] != 'open') return _refuse('bad_parcel', 'Balík nie je otvorený balík tejto výdajky');
    p['units'] = ((p['units'] as num?) ?? 0) + (o['parts'] as List).length;
    mergeOrders.remove(o);
    onCart.removeWhere((x) => x['order_id'] == b['order_id']);
    return _json(200, {'order_id': b['order_id'], 'parcel_id': b['parcel_id'], 'order_status': 'picked'});
  }

  Map<String, Object?> _batchJson() {
    final collect = <String, Map<String, Object?>>{};
    for (final r in pickRows) {
      final g = collect.putIfAbsent(
        '${r['location_id']}/${r['item_id']}',
        () => {
          'location_id': r['location_id'],
          'location_code': r['location_code'] ?? r['place_code'],
          'place_code': r['place_code'],
          'location_kind': r['location_kind'] ?? 'storage', // a tag stop lies on the place place_id (review v19 V10)
          'place_id': r['place_id'] ?? r['location_id'],
          'item_id': r['item_id'],
          'sku': r['sku'],
          'item_name': r['item_name'],
          'uom': r['uom'],
          'qty': '0',
        },
      );
      g['qty'] = '${num.parse('${g['qty']}') + num.parse('${r['qty_to_pick']}')}';
    }
    return {
      'run_id': 12,
      'wave_id': 4,
      'method': 'batch',
      'status': _runLive ? 'in_progress' : 'done',
      'assigned_to': 5,
      'cart_code': cartCode,
      'merge_location_id': mergeRun ? 107 : null,
      'merge_code': mergeRun ? 'EXPED' : null,
      'cart_dropped_at': cartDropped ? '2026-12-05T10:00:00+00:00' : null,
      'planned_m': '20',
      'slots': [],
      'stops': [],
      'collect': collect.values.toList(),
      'cart': [
        for (final r in onCart) {...r, 'qty': r['qty_to_pick']},
      ],
    };
  }

  List<Map<String, Object?>> _sortTargets(int itemId) => [
    for (final r in onCart)
      if (r['item_id'] == itemId)
        {
          'order_id': r['order_id'],
          'slot_no': r['slot_no'],
          'qty': r['qty_to_pick'],
          'parcels': [
            for (final p in parcels.values)
              if (p['outbound_order_id'] == r['order_id']) p['parcel_id'],
          ],
        },
  ];

  Map<String, Object?> _runJson() => batchRun
      ? _batchJson()
      : {
          'run_id': 12,
          'wave_id': 4,
          'method': 'cluster',
          'status': 'assigned',
          'assigned_to': 5,
          'zone_code': null,
          'space_code': null,
          'cart_code': null,
          'planned_m': '42.5',
          'tasks_total': 2,
          'tasks_done': 2 - pickRows.length,
          'slots': [
            {
              'slot_no': 1,
              'order_id': 3,
              'erp_doc_no': 'VY-001',
              'order_status': 'picking',
              'customer_ref': 'K1',
              'parcels': [
                for (final p in parcels.values)
                  if (p['outbound_order_id'] == 3) {'parcel_id': p['parcel_id'], 'sscc': p['sscc']},
              ],
            },
          ],
          'stops': [
            for (final (i, r) in pickRows.indexed) {...r, 'stop_seq': i + 1, 'slot_no': 1},
          ],
        };

  /// GET /v1/items/{id} (V-K6): the brake pads have an English name, two EANs and two photos.
  final itemDetails = <int, Map<String, Object?>>{
    40: {
      'item_id': 40, 'sku': 'BRZ-100', 'name': 'Brzdové platničky', 'uom': 'ks', 'is_active': true,
      'barcodes': ['8580000000001', '4006633000017'], 'erp_codes': ['BRZ-100'], 'names': {'en': 'Brake pads'},
      'codes': [
        {'kind': 'oe', 'code': '1K0698151'},
        {'kind': 'tecdoc', 'code': 'TD4711'},
      ], // P3.3
      'images': [
        {'seq': 1, 'content_type': 'image/png', 'size_bytes': 68, 'sha256': 'a' * 64},
        {'seq': 2, 'content_type': 'image/png', 'size_bytes': 68, 'sha256': 'b' * 64},
      ],
    },
    41: {
      'item_id': 41,
      'sku': 'FIL-200',
      'name': 'Olejový filter',
      'uom': 'ks',
      'is_active': true,
      'barcodes': <String>[],
      'erp_codes': ['FIL-200'],
      'names': <String, String>{},
      'images': <Object>[],
    },
  };
  static final onePixelPng = base64Decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  );

  /// Lines of the orders as first offered (task id -> row); with [pickedQty] and [shortTasks] they make the order
  /// detail GET /v1/outbound-orders/{id} (V-O1…V-O3).
  final orderLines = <int, Map<String, Object?>>{};
  final shortTasks = <int>{};
  final orderNotes = <int, String>{}; // order id -> the ERP's note (P1.2); a line's note is 'line_note' of its row
  var shortReasons = <Map<String, Object?>>[]; // P4.2: the warehouse's reasons of a shortage; empty = not asked
  var shortReasonReads = 0;

  Map<String, Object?> _orderJson(int id) {
    final lines = [
      for (final x in orderLines.values)
        if (x['order_id'] == id) x,
    ];
    return {
      'order_id': id,
      'erp_doc_no': lines.firstOrNull?['erp_doc_no'],
      'status': 'picking',
      'note': orderNotes[id],
      'lines': [
        for (final x in lines)
          () {
            final ordered = num.parse('${x['qty_to_pick']}');
            final picked = pickedQty[x['task_id']] ?? 0;
            return {
              'line_id': x['task_id'],
              'line_no': x['task_id'],
              'item_id': x['item_id'],
              'sku': x['sku'],
              'item_name': x['item_name'],
              'uom': x['uom'],
              'status': 'allocated',
              'qty_ordered': '$ordered',
              'qty_picked': '$picked',
              'qty_short': shortTasks.contains(x['task_id']) ? '${ordered - picked}' : '0',
            };
          }(),
      ],
      'allocations': [
        for (final x in pickRows)
          if (x['order_id'] == id)
            {
              'line_id': x['task_id'],
              'location_code': x['location_code'],
              'qty': x['qty_to_pick'],
              'picked_qty': '0',
              'short_qty': '0',
            },
      ],
      'parcels': [
        for (final p in parcels.values)
          if (p['outbound_order_id'] == id)
            {...p, 'units': '${p['units'] ?? 0}', 'item_count': (p['content'] as List?)?.length ?? 0},
      ],
    };
  }

  List<Map<String, Object?>> pickRows = [
    {
      'task_id': 7,
      'order_id': 3,
      'erp_doc_no': 'VY-001',
      'item_id': 40,
      'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky',
      'uom': 'ks',
      'location_id': 101,
      'place_code': 'A-01-02',
      'location_code': 'A-01-02',
      'qty_to_pick': '2.000',
      'later_at': null,
    },
  ];

  static const locations = <String, Map<String, Object?>>{
    'A-01-02': {'location_id': 101, 'kind': 'storage'},
    'B-05-01': {'location_id': 102, 'kind': 'storage'},
    'RAMPA': {'location_id': 103, 'kind': 'receiving'},
    'TG0000000026': {
      'location_id': 104, 'kind': 'tag', 'tag_item_id': 40, // tag of BRZ-100 at A-01-02
      'tag_sku': 'BRZ-100', 'tag_item_name': 'Brzdové platničky', 'tag_uom': 'ks',
    },
    'TG0000000034': {
      'location_id': 105, 'kind': 'tag', 'tag_item_id': 41, // tag with filters on the ramp
      'tag_sku': 'FIL-200', 'tag_item_name': 'Olejový filter', 'tag_uom': 'ks',
    },
    'KARANTENA': {'location_id': 106, 'kind': 'quarantine'},
    'EXPED': {'location_id': 107, 'kind': 'staging'},
    'A-01-03': {'location_id': 108, 'kind': 'storage'}, // the shelf next to A-01-02, nothing of the order there
    'NEZARADENE': {'location_id': 109, 'kind': 'storage'},
    // codes taken over from another system (Z72): tags, but not of the TG… form
    '1127D1LD': {
      'location_id': 110,
      'kind': 'tag',
      'tag_item_id': 40,
      'parent_id': 109,
      'parent_code': 'NEZARADENE',
      'tag_sku': 'BRZ-100',
      'tag_item_name': 'Brzdové platničky',
      'tag_uom': 'ks',
    },
    'VOZ-01': {'location_id': 112, 'kind': 'cart'}, // a cart: an ordinary location of a move (Z92)
    '1127D1LE': {
      'location_id': 111,
      'kind': 'tag',
      'tag_item_id': 41,
      'parent_id': 109,
      'parent_code': 'NEZARADENE',
      'tag_sku': 'FIL-200',
      'tag_item_name': 'Olejový filter',
      'tag_uom': 'ks',
    },
  };
  final Map<String, int> tagParents = {}; // tag code -> place it was moved to (tag_move)
  bool moveToPlaces = false; // putaway also writes the stock at the target place (not only onto the cart)

  /// Suggested places of a move (Z91): places of an item (best first); a place marked full for it is skipped.
  final fullPlaces = <(int, int)>{};
  final suggestPlaces = <int, List<int>>{40: [101, 102], 41: []};

  /// Like putaway.suggest: the first place of the item that is neither full nor the source; the others with it.
  Map<String, Object?> _suggestion(int itemId, int? exclude) {
    final pl = [
      for (final p in suggestPlaces[itemId] ?? const <int>[])
        if (p != exclude && !fullPlaces.contains((p, itemId))) p,
    ];
    return {
      'location_id': pl.firstOrNull,
      'location_code': pl.isEmpty ? null : _codeOf(pl.first),
      'rule': pl.isEmpty ? null : 'same_item',
      'others': [for (final p in pl.skip(1)) {'location_id': p, 'location_code': _codeOf(p), 'qty': '3.000'}],
    };
  }

  /// GET /v1/work/putaway: the ramp, or one source location (a place, a cart); rows by the route of the suggestions
  /// (here by the code of the suggested place), rows without a suggestion last.
  /// moveLimit = the limit of the list (the server gives at most 200 rows); itemIds = only these items.
  int? moveLimit;

  /// stock_id of every row the worker took (POST /v1/work/putaway/hold, review v19 V5).
  final List<int> holds = [];

  /// The answer of the hold instead of the suggestion of the list (another worker took that place meanwhile).
  Map<String, Object?>? holdAnswer;

  List<Map<String, Object?>> _moveRows(String? source, [List<String> itemIds = const []]) {
    final rows = [
      for (final s in _stockAt({}))
        if ((source == null ? s['place_code'] == 'RAMPA' : '${locations[s['place_code']]!['location_id']}' == source) &&
            (itemIds.isEmpty || itemIds.contains('${s['item_id']}')))
          {
            ...s,
            'place_id': locations[s['place_code']]!['location_id'],
            'place_kind': locations[s['place_code']]!['kind'],
            'suggestion': _suggestion(s['item_id'] as int, source == null ? null : int.parse(source)),
          },
    ];
    String key(Map<String, Object?> r) => '${(r['suggestion'] as Map)['location_code'] ?? '~'}';
    rows.sort((a, b) => key(a).compareTo(key(b)));
    return moveLimit == null || itemIds.isNotEmpty ? rows : rows.take(moveLimit!).toList();
  }

  /// "total" of GET /v1/work/putaway: all rows waiting, also those cut by moveLimit.
  int _moveTotal(String? source) {
    final limit = moveLimit;
    moveLimit = null;
    try {
      return _moveRows(source).length;
    } finally {
      moveLimit = limit;
    }
  }

  /// Z82: tags issued long ago (in the former system) that may turn up on a shelf; tag_return puts one back.
  final Map<String, Map<String, Object?>> issuedTags = {
    '1C22C8AK': {
      'code': '1C22C8AK',
      'item_id': 42,
      'sku': 'UHOLNIK-90',
      'name': 'Úholník 90',
      'uom': 'ks',
      'qty': '10.000',
      'issued_on': '2022-01-20',
      'issued_to': 'Zamestnanec 17 – súkromná spotreba',
    },
    '1B18FP0N': {
      'code': '1B18FP0N',
      'item_id': 43,
      'sku': 'UHOLNIK-70',
      'name': 'Úholník 70',
      'uom': 'ks',
      'qty': '25.000',
      'issued_on': '2022-01-20',
      'issued_to': null,
    },
  };
  final Map<String, Map<String, Object?>> returnedTags = {}; // code -> {sku, name, uom, parent_id}

  /// Customer returns: DV-5 announced by the ERP (2 brake pads); new ones get numbers VR70, VR71, …
  List<Map<String, Object?>> returnOrders = [
    {
      'order_id': 5,
      'erp_doc_no': 'DV-5',
      'origin': 'erp',
      'orig_doc_no': null,
      'kind': 'customer_return',
      'status': 'expected',
      'line_count': 1,
      'qty_expected': '2.000',
      'qty_received': '0.000',
    },
  ];
  Map<int, List<Map<String, Object?>>> returnLines = {
    5: [
      {
        'line_id': 81,
        'line_no': 1,
        'item_id': 40,
        'sku': 'BRZ-100',
        'item_name': 'Brzdové platničky',
        'uom': 'ks',
        'qty_expected': '2.000',
        'qty_received': '0.000',
        'status': 'open',
        'return_reason': null,
        'return_condition': null,
      },
    ],
  };
  List<Map<String, Object?>> returnReasons = [
    {'code': 'WRONG_PART', 'name': 'Nesprávny diel'},
    {'code': 'TRANSPORT', 'name': 'Poškodené pri preprave'},
  ];

  /// Returns closed or cancelled on this server (they still answer GET, like the real one).
  final closedReturns = <Map<String, Object?>>[];
  final _returnOf = <int, int>{}; // stock id -> the return it came on

  /// Like returns.py receive_return: a closed return takes nothing, damaged goods go only to quarantine.
  http.Response? _returnRefusal(Map<String, dynamic> b) {
    if (!returnOrders.any((o) => o['order_id'] == b['order_id'])) {
      final o = closedReturns.where((o) => o['order_id'] == b['order_id']).firstOrNull;
      return _refuse('bad_state', 'Vratka ${o?['erp_doc_no']} je ${o?['status']}');
    }
    if (num.parse('${b['qty']}') <= 0) return _refuse('bad_qty', 'Počet musí byť väčší ako 0');
    if (num.parse('${b['qty']}') > qtyMax) return _refuse('bad_qty', 'Riadok zásoby by mal viac ako $qtyMax');
    if (b['condition'] == 'damaged' && b['location_id'] != 106) {
      return _refuse('quarantine_required', 'Poškodený tovar patrí do karantény');
    }
    return null;
  }

  void _addReturned(int orderId, Map<String, Object?> line, num q) {
    line['qty_received'] = '${num.parse('${line['qty_received']}') + q}';
    returnOrders.firstWhere((o) => o['order_id'] == orderId)['qty_received'] =
        '${returnLines[orderId]!.fold<num>(0, (s, l) => s + num.parse('${l['qty_received']}'))}';
  }

  /// Like receipt.py close_receipt for a return: one from the ERP where nothing came is closed by the office, the sum
  /// per item is compared (a piece in another condition is a line of its own), one started here has nothing to compare.
  http.Response _closeReturn(Map<String, dynamic> b) {
    final order = returnOrders.firstWhere((o) => o['order_id'] == b['order_id']);
    if (order['status'] != 'receiving') {
      return order['origin'] == 'wms'
          ? _refuse('bad_state', 'Vratka ${order['erp_doc_no']} je ${order['status']}')
          : _json(403, {'error': 'forbidden', 'message': 'Uzavrieť vratku, na ktorú nič neprišlo, môže kancelária'});
    }
    final lines = returnLines[b['order_id']]!;
    num sum(Object? item, String key) =>
        lines.where((l) => l['item_id'] == item).fold<num>(0, (s, l) => s + num.parse('${l[key]}'));
    final diff = [
      if (order['origin'] != 'wms')
        for (final l in lines)
          if (sum(l['item_id'], 'qty_expected') != sum(l['item_id'], 'qty_received'))
            {'line_no': l['line_no'], 'expected': l['qty_expected'], 'received': l['qty_received']},
    ];
    if (diff.isNotEmpty && b['confirm_discrepancies'] != true) {
      return _json(409, {'error': 'discrepancies', 'message': 'Vratka má rozdiely', 'data': {'lines': diff}});
    }
    returnOrders.remove(order);
    closedReturns.add({...order, 'status': 'closed'});
    return _json(200, {'order_id': b['order_id'], 'status': 'closed', 'discrepancies': diff.length});
  }

  Map<String, Object?> _receiveReturn(Map<String, dynamic> b) {
    final lines = returnLines[b['order_id']]!;
    var l = lines
        .where(
          (x) =>
              x['item_id'] == b['item_id'] &&
              x['return_reason'] == b['reason'] &&
              x['return_condition'] == b['condition'],
        )
        .firstOrNull;
    l ??= lines.where((x) => x['item_id'] == b['item_id'] && x['return_reason'] == null).firstOrNull;
    if (l == null) {
      l = {
        'line_id': 90 + lines.length,
        'line_no': lines.length + 1,
        'item_id': b['item_id'],
        'sku': b['item_id'] == 40 ? 'BRZ-100' : 'FIL-200',
        'item_name': '',
        'uom': 'ks',
        'qty_expected': '0.000',
        'qty_received': '0.000',
        'status': 'open',
      };
      lines.add(l);
    }
    l['return_reason'] = b['reason'];
    l['return_condition'] = b['condition'];
    _addReturned(b['order_id'] as int, l, num.parse('${b['qty']}'));
    final stockId = 900 + receipts.length;
    receipts[stockId] = (l['line_id'] as int, num.parse('${b['qty']}'));
    _returnOf[stockId] = b['order_id'] as int;
    returnOrders.firstWhere((o) => o['order_id'] == b['order_id'])['status'] = 'receiving';
    return {
      'stock_id': stockId,
      'line_id': l['line_id'],
      'qty_received': l['qty_received'],
      'hold': b['condition'] == 'damaged' ? 'DAMAGED' : null,
    };
  }

  static const items = {'8580000000001': 40, 'BRZ-100': 40, '8580000000099': 41};

  /// P3.3: other codes (normalized) -> (kind, items); one OE code of two makers.
  static const otherCodes = {
    '1K0698151': ('oe', [40, 41]),
    'TD4711': ('tecdoc', [40]),
  };

  /// GET /v1/movements (P3.2), newest first: brake pads received on the ramp, 3 put away to B-05-01.
  List<Map<String, Object?>> movements = [
    {
      'movement_id': 2,
      'occurred_at': '2026-12-17T09:15:00Z',
      'kind': 'putaway',
      'item_id': 40,
      'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky',
      'uom': 'ks',
      'qty': '3.000',
      'from_location_id': 103,
      'from_place_code': 'RAMPA',
      'to_location_id': 102,
      'to_place_code': 'B-05-01',
      'login': null,
      'display_name': null,
    },
    {
      'movement_id': 1,
      'occurred_at': '2026-12-17T08:00:00Z',
      'kind': 'receipt',
      'item_id': 40,
      'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky',
      'uom': 'ks',
      'qty': '13.000',
      'from_location_id': null,
      'from_place_code': null,
      'to_location_id': 103,
      'to_place_code': 'RAMPA',
      'login': null,
      'display_name': null,
    },
  ];

  static Map<String, Object?> _itemRow(int id, String kind) => {
    'item_id': id,
    'sku': id == 40 ? 'BRZ-100' : 'FIL-200',
    'name': id == 40 ? 'Brzdové platničky' : 'Olejový filter',
    'uom': 'ks',
    'matched_kind': kind,
  };

  List<Map<String, Object?>> zones = [
    {'zone_id': 1, 'warehouse_id': 1, 'code': 'A', 'name': 'A', 'locations': 12, 'last_code': 'A-01-02'},
  ];
  final createdLocations = <String>[]; // codes of create_location / create_locations

  /// People and their roles (admin, Z80): GET /v1/users, save_user, POST /v1/users/{login}/pin.
  List<Map<String, Object?>> users = [
    {
      'user_id': 5,
      'login': 'jano',
      'display_name': 'Ján',
      'is_active': true,
      'has_pin': true,
      'roles': ['admin'],
    },
    {
      'user_id': 7,
      'login': 'dielna',
      'display_name': 'Dielňa',
      'is_active': true,
      'has_pin': true,
      'roles': ['locations', 'receiver'],
    },
    {
      'user_id': 8,
      'login': 'erp',
      'display_name': 'ERP',
      'is_active': true,
      'has_pin': false,
      'roles': ['integration'],
      'service': true,
    },
  ];
  final pins = <String, String>{}; // login → PIN set by POST /v1/users/{login}/pin

  /// Issue without a document and loans: reasons, one known borrower, filters lent to him and overdue.
  List<Map<String, Object?>> issueReasons = [
    {'code': 'DAMAGED', 'name': 'Poškodené'},
    {'code': 'SAMPLE', 'name': 'Vzorka'},
    {'code': 'PROJ', 'name': 'Na projekt', 'project_required': true},
  ];
  List<Map<String, Object?>> projects = [
    {'code': 'HALA-12', 'name': 'Hala Senec'},
  ];
  List<Map<String, Object?>> borrowers = [
    {'borrower_id': 3, 'ident': 'OS-42', 'name': 'Ján Kováč', 'is_active': true, 'open_loans': 1},
  ];
  List<Map<String, Object?>> loans = [
    {
      'loan_id': 80,
      'loan_no': 'VP80',
      'status': 'open',
      'borrower_id': 3,
      'ident': 'OS-42',
      'borrower_name': 'Ján Kováč',
      'item_id': 41,
      'sku': 'FIL-200',
      'uom': 'ks',
      'qty': '2.000',
      'outstanding_qty': '2.000',
      'due_on': '2026-12-01', // fixed date: long past = overdue
      'overdue': true,
    },
  ];

  Map<String, Object?> _lend(Map<String, dynamic> b) {
    var who = borrowers.where((x) => x['borrower_id'] == b['borrower_id'] || x['ident'] == b['ident']).firstOrNull;
    if (who == null) {
      who = {'borrower_id': 4 + borrowers.length, 'ident': b['ident'], 'name': b['name'], 'is_active': true};
      borrowers.add(who);
    }
    final id = 81 + loans.length - 1;
    loans.add({
      'loan_id': id,
      'loan_no': 'VP$id',
      'status': 'open',
      'borrower_id': who['borrower_id'],
      'ident': who['ident'],
      'borrower_name': who['name'],
      'item_id': b['item_id'],
      'sku': b['item_id'] == 40 ? 'BRZ-100' : 'FIL-200',
      'uom': 'ks',
      'qty': b['qty'],
      'outstanding_qty': b['qty'],
      'due_on': b['due_on'],
      'overdue': false,
      'from_location_id': b['location_id'],
      'from_location_code': locations.entries.firstWhere((e) => e.value['location_id'] == b['location_id']).key,
    });
    return {'loan_id': id, 'loan_no': 'VP$id', 'borrower_id': who['borrower_id'], 'ident': who['ident']};
  }

  Map<String, Object?> _returnLoan(Map<String, dynamic> b) {
    final l = loans.firstWhere((x) => x['loan_id'] == b['loan_id']);
    final rest = num.parse('${l['outstanding_qty']}') - num.parse('${b['qty']}');
    l['outstanding_qty'] = '$rest';
    if (rest <= 0) loans.remove(l);
    return {
      'loan_id': l['loan_id'],
      'status': rest <= 0 ? 'closed' : 'open',
      if (b.containsKey('condition')) 'hold': b['condition'] == 'damaged' ? 'DAMAGED' : null,
    };
  }

  static Map<String, Object?> stockRow(
    int stockId,
    int itemId,
    String locCode,
    String placeCode,
    String qty, {
    String allocated = '0.000',
  }) => {
    'stock_id': stockId,
    'item_id': itemId,
    'sku': itemId == 40 ? 'BRZ-100' : 'FIL-200',
    'item_name': itemId == 40 ? 'Brzdové platničky' : 'Olejový filter',
    'uom': 'ks',
    'location_id': locations[locCode]!['location_id'],
    'location_code': locCode,
    'location_kind': locations[locCode]!['kind'],
    'place_code': placeCode,
    'qty': qty,
    'allocated_qty': allocated,
    'hold_code': null,
    'erp_pending': false,
  };

  /// Stock in the warehouse: on the ramp 10 brake pads, a tag with 4 filters; at B-05-01 3 brake pads (1 reserved).
  late List<Map<String, Object?>> stock = [
    stockRow(201, 40, 'RAMPA', 'RAMPA', '10.000'),
    stockRow(202, 41, 'TG0000000034', 'RAMPA', '4.000'),
    stockRow(203, 40, 'B-05-01', 'B-05-01', '3.000', allocated: '1.000'),
  ];

  /// Counting: round 301 at A-01-02 (brake pads loose and in tag TG0000000026), round 302 at B-05-01.
  List<Map<String, Object?>> countRows = [
    {
      'count_location_id': 301,
      'count_id': 9,
      'location_id': 101,
      'location_code': 'A-01-02',
      'scope': 'full',
      'status': 'pending',
      'sku': null,
    },
    {
      'count_location_id': 302,
      'count_id': 9,
      'location_id': 102,
      'location_code': 'B-05-01',
      'scope': 'full',
      'status': 'pending',
      'sku': null,
    },
  ];
  bool countStarted = false;

  /// counting.py Z81 (setting count_check): undecided items and totals that differ from [countExpected] stop
  /// "finish"; a check count (mode check) decides. Off by default, as the older tests count without it.
  bool countCheck = false;
  final countExpected = <String, num>{'40': 3, 'TG0000000026': 2}; // key: tag code or item id
  final countChecks = <String, num>{};
  bool moveBetweenEntries = false; // the next "add" finds the item moved since the first entry
  List<Map<String, Object?>> entries = [
    {
      'item_id': 40,
      'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky',
      'uom': 'ks',
      'tag_code': null,
      'entered': false,
      'qty_counted': null,
      'needs_recount': false,
    },
    {
      'item_id': 40,
      'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky',
      'uom': 'ks',
      'tag_code': 'TG0000000026',
      'entered': false,
      'qty_counted': null,
      'needs_recount': false,
    },
  ];

  /// Receiving: receipt PR-7 with brake pads (10), filters (5) and a line with an unknown item.
  List<Map<String, Object?>> inboundOrders = [
    {
      'order_id': 7,
      'erp_doc_no': 'PR-7',
      'supplier_ref': 'Dodávateľ s.r.o.',
      'status': 'expected',
      'line_count': 3,
      'qty_expected': '15.000',
      'qty_received': '0.000',
    },
  ];
  List<Map<String, Object?>> inboundLines = [
    {
      'line_id': 61,
      'line_no': 1,
      'item_id': 40,
      'sku': 'BRZ-100',
      'item_name': 'Brzdové platničky',
      'uom': 'ks',
      'qty_expected': '10.000',
      'qty_received': '0.000',
      'status': 'open',
      'error_text': null,
    },
    {
      'line_id': 62,
      'line_no': 2,
      'item_id': 41,
      'sku': 'FIL-200',
      'item_name': 'Olejový filter',
      'uom': 'ks',
      'qty_expected': '5.000',
      'qty_received': '0.000',
      'status': 'open',
      'error_text': null,
    },
    {
      'line_id': 63,
      'line_no': 3,
      'item_id': null,
      'sku': null,
      'erp_item_code': 'XYZ-1',
      'item_name': null,
      'uom': null,
      'qty_expected': '1.000',
      'qty_received': '0.000',
      'status': 'error',
      'error_text': 'Neznámy artikel',
    },
  ];
  final receipts = <int, (int, num)>{}; // stock id -> (line id, qty)
  final tagPlaces = <String, int>{}; // tag code -> location id it was received on
  Map<String, String> lastInboundQuery = {};

  Map<String, Object?> _line(int id) => inboundLines.firstWhere((l) => l['line_id'] == id);

  void _addReceived(int lineId, num q) {
    final l = _line(lineId);
    final total = num.parse('${l['qty_received']}') + q;
    l['qty_received'] = '$total';
    l['status'] = total <= 0 ? 'open' : (total >= num.parse('${l['qty_expected']}') ? 'complete' : 'partial');
  }

  http.Response _closeReceipt(Map<String, dynamic> b) {
    final order = inboundOrders.where((o) => o['order_id'] == b['order_id']).firstOrNull;
    if (order == null || order['status'] != 'receiving') {
      // receipt.py: only a receipt being received is closed
      return _refuse('bad_state', 'Príjemka ${order?['erp_doc_no'] ?? 'PR-7'} je ${order?['status'] ?? 'closed'}');
    }
    final diff = [
      for (final l in inboundLines)
        if (l['status'] != 'error' && num.parse('${l['qty_received']}') != num.parse('${l['qty_expected']}'))
          {'line_no': l['line_no'], 'expected': l['qty_expected'], 'received': l['qty_received']},
    ];
    if (diff.isNotEmpty && b['confirm_discrepancies'] != true) {
      return _json(409, {
        'error': 'discrepancies',
        'message': 'Príjemka má rozdiely',
        'data': {'lines': diff},
      });
    }
    inboundOrders.remove(order);
    closedInbound.add({...order, 'status': 'closed'});
    return _json(200, {'order_id': b['order_id'], 'status': 'closed', 'discrepancies': diff.length});
  }

  Object _countScan(Map<String, dynamic> b) {
    if (!countRows.any((r) => r['location_id'] == b['location_id'] && r['count_id'] == b['count_id'])) {
      return _refuse('not_found', 'Lokácia ${b['location_id']} nemá v inventúre ${b['count_id']} otvorené kolo');
    }
    final tag = b['tag_code'] as String?;
    var itemId = b['item_id'] as int?;
    if (tag != null) {
      final loc = locations[tag];
      if (loc == null || loc['kind'] != 'tag') {
        return _refuse('unknown_tag', 'Nálepka $tag nie je v systéme — tovar spočítaj bez nálepky');
      }
      if (itemId != null && itemId != loc['tag_item_id']) {
        return _refuse('wrong_item', 'Nálepka $tag patrí inému artiklu');
      }
      itemId = loc['tag_item_id'] as int;
    } else if (itemId == null) {
      return _refuse('item_required', 'Chýba artikel');
    }
    countStarted = true;
    var e = entries.where((x) => x['tag_code'] == tag && (tag != null || x['item_id'] == itemId)).firstOrNull;
    if (e == null) {
      e = {
        'item_id': itemId,
        'sku': itemId == 40 ? 'BRZ-100' : 'FIL-200',
        'item_name': '',
        'uom': 'ks',
        'tag_code': tag,
        'entered': false,
        'qty_counted': null,
        'needs_recount': false,
      };
      entries.add(e);
    }
    final key = tag ?? '$itemId';
    final mode = b['mode'];
    final entered = e['entered'] == true && e['needs_recount'] != true;
    if (mode == 'check') {
      if (!entered) return _refuse('bad_state', 'Artikel ešte nie je spočítaný — najprv zadaj počet');
      final moved = moveBetweenEntries;
      moveBetweenEntries = false;
      if (moved) {
        e['needs_recount'] = true;
        countChecks.remove(key);
      } else {
        countChecks[key] = num.parse('${b['qty']}');
      }
      return {'entry_id': 1, 'count_location_id': 301, 'qty_counted': e['qty_counted'], 'needs_recount': moved};
    }
    if (mode == 'not_found') {
      if (num.parse('${b['qty']}') != 0) return _refuse('bad_qty', 'Nenašiel som = počet 0');
      if (entered) return _refuse('bad_state', 'Artikel už je spočítaný — oprav počet');
      e
        ..['qty_counted'] = '0'
        ..['entered'] = true
        ..['needs_recount'] = false;
      countChecks[key] = 0;
      return {'entry_id': 1, 'count_location_id': 301, 'qty_counted': '0', 'needs_recount': false};
    }
    countChecks.remove(key);
    final now = num.parse('${e['qty_counted'] ?? 0}');
    if (b['from_qty'] != null && num.parse('${b['from_qty']}') != now) {
      return _refuse('count_conflict', 'Medzitým zadal niekto iný', {'qty_counted': e['qty_counted']});
    }
    final q = num.parse('${b['qty']}');
    final first = e['entered'] != true || b['mode'] == 'recount';
    final total = b['mode'] == 'add' && !first ? now + q : q;
    if (total > qtyMax) return _refuse('bad_qty', 'Počet $total je o viac ako $qtyMax nad stavom — skontroluj zadanie');
    e['qty_counted'] = '$total';
    e['entered'] = true;
    final late = _before(b['client_time'], colleagueMoved[(b['location_id'], itemId)]);
    e['needs_recount'] = late || !first && (moveBetweenEntries || e['needs_recount'] == true);
    moveBetweenEntries = false;
    return {
      'entry_id': 1,
      'count_location_id': 301,
      'qty_counted': e['qty_counted'],
      'needs_recount': e['needs_recount'],
    };
  }

  int recountRounds = 0; // rounds made for places finished not fully counted

  /// counting.py Z4: a place finished not fully counted gets a new round (a new count) and is counted again from the
  /// start; the entries of the place are those of the new round.
  void _recountRound(Map<String, Object?> round) {
    recountRounds++;
    countChecks.clear();
    countRows.add({
      ...round,
      'count_location_id': 400 + recountRounds,
      'count_id': 20 + recountRounds,
      'status': 'pending',
    });
    countStarted = false;
    for (final e in entries) {
      e
        ..['entered'] = false
        ..['qty_counted'] = null
        ..['needs_recount'] = false;
    }
  }

  /// core.py QTY_MAX: no row of stock and no count holds more.
  static const qtyMax = 1000000;

  /// A refused command, counted in [refused].
  http.Response _refuse(String code, String message, [Object? data]) {
    refused++;
    return _json(409, {'error': code, 'message': message, 'data': ?data});
  }

  /// V-B3 like outbound._one_open: null = the rule does not apply / the other parcels were closed,
  /// else the refusal parcel_still_open.
  http.Response? _oneOpen(Object? orderId, bool? closeOpen, Object? keep, {String? area}) {
    if (closeOpen == null) return null;
    final still = [
      for (final p in parcels.values)
        if (p['outbound_order_id'] == orderId &&
            p['status'] == 'open' &&
            p['parcel_id'] != keep &&
            (area == null || (p['pick_area'] ?? '') == area))
          p,
    ];
    if (still.isNotEmpty && !closeOpen) {
      return _refuse('parcel_still_open', 'Balík ${still.first['sscc']} je ešte otvorený', {
        'parcel_id': still.first['parcel_id'],
        'sscc': still.first['sscc'],
      });
    }
    for (final p in still) {
      p['status'] = ((p['units'] as num?) ?? 0) == 0 ? 'cancelled' : 'closed';
    }
    return null;
  }

  /// Receipts closed on this server (they still answer GET, like the real one).
  final closedInbound = <Map<String, Object?>>[];

  /// New tags made by receiving into them (code -> item), like receipt.py creates the tag location.
  final receivedTags = <String, int>{};

  /// Stock rows taken back by an undo (correct_receipt): nothing is left in them.
  final undoneReceipts = <int>{};

  /// Like receipt.py receive: a closed receipt or a line in error takes nothing, goods go to a place (not into a
  /// tag as the place), a tag holds one item. Null = the receipt may be written.
  http.Response? _receiveRefusal(Map<String, dynamic> b) {
    final l = _line(b['inbound_line_id'] as int);
    final order = inboundOrders.where((o) => o['order_id'] == 7).firstOrNull;
    if (order == null) return _refuse('bad_state', 'Príjemka PR-7 je closed');
    if (!const ['open', 'partial', 'complete'].contains(l['status'])) {
      return _refuse('bad_state', 'Riadok ${l['line_no']} je ${l['status']}: ${l['error_text'] ?? ''}');
    }
    if (num.parse('${b['qty']}') <= 0) return _refuse('bad_qty', 'Počet musí byť väčší ako 0');
    if (num.parse('${b['qty']}') > qtyMax) return _refuse('bad_qty', 'Riadok zásoby by mal viac ako $qtyMax');
    final place = locations.entries.where((e) => e.value['location_id'] == b['location_id']).firstOrNull;
    if (place == null) return _refuse('not_found', 'Lokácia ${b['location_id']} neexistuje');
    if (place.value['kind'] == 'tag') {
      return _refuse('bad_location', 'Lokácia ${place.key} je nálepka — prijíma sa na lokáciu (s nálepkou)');
    }
    final tag = b['tag_code'] as String?;
    if (tag != null) {
      final holds = locations[tag]?['tag_item_id'] as int? ?? receivedTags[tag];
      if (holds != null && holds != l['item_id']) return _refuse('wrong_item', 'Nálepka $tag patrí inému artiklu');
    }
    return null;
  }

  /// Like receipt.py correct_receipt: only while the receipt is open, at most what the line has received and what
  /// is left in that stock row. Null = the undo may be written.
  http.Response? _undoRefusal(Map<String, dynamic> b) {
    final r = receipts[b['stock_id']];
    if (r == null) return _refuse('not_found', 'Zásoba ${b['stock_id']} neexistuje');
    if (_returnOf[b['stock_id']] case final id?) {
      if (!returnOrders.any((o) => o['order_id'] == id)) {
        return _refuse('bad_state', 'Vratka $id je closed — oprava už iba inventúrou');
      }
      final line = returnLines[id]!.firstWhere((l) => l['line_id'] == r.$1);
      if (num.parse('${b['qty']}') > num.parse('${line['qty_received']}')) {
        return _refuse('bad_qty', 'Riadok má prijatých ${line['qty_received']}');
      }
      return undoneReceipts.contains(b['stock_id'])
          ? _refuse('insufficient_stock', 'Zásoba ${b['stock_id']} nemá voľných ${b['qty']}')
          : null;
    }
    if (!inboundOrders.any((o) => o['order_id'] == 7 && o['status'] == 'receiving')) {
      return _refuse('bad_state', 'Príjemka PR-7 je closed — oprava už iba inventúrou');
    }
    final q = num.parse('${b['qty']}');
    if (q > num.parse('${_line(r.$1)['qty_received']}')) {
      return _refuse('bad_qty', 'Riadok má prijatých ${_line(r.$1)['qty_received']}');
    }
    if (undoneReceipts.contains(b['stock_id']) || q > r.$2) {
      return _refuse('insufficient_stock', 'Zásoba ${b['stock_id']} nemá voľných $q');
    }
    return null;
  }

  static String _codeOf(int locationId) =>
      locations.entries.firstWhere((e) => e.value['location_id'] == locationId).key;

  List<Map<String, Object?>> _stockAt(Map<String, String> q) => [
    for (final s in stock)
      if ((num.parse('${s['qty']}') > 0) &&
          (q['tag_code'] == null || s['location_code'] == q['tag_code']) &&
          (q['item_id'] == null || '${s['item_id']}' == q['item_id']) &&
          (!strictFilters || q['location_id'] == null || '${s['location_id']}' == q['location_id']) &&
          (q['location_code'] == null || s['place_code'] == q['location_code']))
        s,
  ];

  http.Response _json(int status, Object body) =>
      http.Response.bytes(utf8.encode(jsonEncode(body)), status, headers: {'content-type': 'application/json'});

  int inFlight = 0; // requests asked and not answered yet (slow Wi-Fi)

  /// Warehouse rules no app action may get past, checked after every request — also one whose answer got lost
  /// (#241): nothing is written into a closed or cancelled parcel or into a closed receipt. What a closed document
  /// held is remembered when it is first seen closed; any later change is a violation. Independent of the command
  /// handlers above, so a way around their refusals shows up too.
  final worldViolations = <String>[];

  /// Error codes of the refused commands, in order.
  final refusalCodes = <String>[];
  final refusedSteps = <String, String>{}; // step id -> the code of its last refusal
  final _sealedParcels = <Object?, String>{};
  final _sealedReturns = <Object?, String>{};
  final _sealedReceipts = <Object?, (List<Map<String, Object?>>, String)>{};

  void _checkWorld(String request) {
    for (final p in parcels.values) {
      final id = p['parcel_id'];
      final now = '${p['status']} ${p['units'] ?? 0} ${jsonEncode(p['content'] ?? const [])}';
      if (p['status'] == 'closed' || p['status'] == 'cancelled') {
        final was = _sealedParcels.putIfAbsent(id, () => now);
        if (was != now) {
          worldViolations.add('$request changed closed parcel $id: "$was" → "$now"');
          _sealedParcels[id] = now;
        }
      } else if (_sealedParcels.remove(id)?.startsWith('cancelled') ?? false) {
        worldViolations.add('$request opened cancelled parcel $id again'); // only a closed parcel is reopened
      }
    }
    String received() => [for (final l in inboundLines) '${l['line_id']}:${l['qty_received']}'].join(' ');
    for (final o in closedInbound) {
      final (lines, was) = _sealedReceipts.putIfAbsent(o['order_id'], () => (inboundLines, received()));
      if (identical(lines, inboundLines) && received() != was) {
        worldViolations.add('$request changed closed receipt ${o['erp_doc_no']}: "$was" → "${received()}"');
        _sealedReceipts[o['order_id']] = (inboundLines, received());
      }
    }
    for (final o in closedReturns) {
      final now = jsonEncode(returnLines[o['order_id']]);
      final was = _sealedReturns.putIfAbsent(o['order_id'], () => now);
      if (was != now) {
        worldViolations.add('$request changed closed return ${o['erp_doc_no']}: "$was" → "$now"');
        _sealedReturns[o['order_id']] = now;
      }
    }
  }

  Future<http.Response> handle(http.Request r) async {
    if (nextCommandLate && r.url.path.startsWith('/v1/commands/')) {
      nextCommandLate = false;
      _late = r;
      throw http.ClientException('no answer in time');
    }
    if (down || (commandsDown && r.url.path.startsWith('/v1/commands/'))) {
      throw http.ClientException('network is unreachable');
    }
    if (silentCommands.any((c) => r.url.path == '/v1/commands/$c')) {
      final id = '${(jsonDecode(r.body) as Map)['step_id']}';
      if (silenceNext != null && !acceptedSteps.contains(id)) {
        silentSteps[id] = silenceNext!;
        everSilent.add(id);
        silenceNext = null;
      }
      if (silentSteps.containsKey(id)) {
        if (silentSteps[id]!) await _handle(r);
        return _json(503, {'error': 'unavailable', 'message': 'The database does not answer'});
      }
    }
    final lose = loseNextGet != null && r.method == 'GET' && r.url.path.startsWith(loseNextGet!);
    if (r.method == 'GET' && unreachable.contains(r.url.path)) throw http.ClientException('network is unreachable');
    inFlight++;
    final http.Response res;
    try {
      res = await _handle(r);
    } finally {
      inFlight--;
      _checkWorld('${r.method} ${r.url.path}');
    }
    if (lose) {
      loseNextGet = null;
      throw http.ClientException('connection reset');
    }
    if (res.statusCode == 200 && r.url.path == '/v1/work/putaway' && !r.url.hasQuery) ramps.add(calls.length);
    if (res.statusCode == 200 && r.url.path == '/v1/work/pick') pickReads++;
    if (_late case final late? when r.url.path == '/v1/sync/steps' && !lateHeld) {
      _late = null;
      await _handle(late);
    }
    if (commandAnswerDelay > Duration.zero && r.url.path.startsWith('/v1/commands/')) {
      await Future<void>.delayed(commandAnswerDelay); // written at once, the answer comes late (review run 256)
    }
    if (answersLost && r.url.path.startsWith('/v1/commands/')) throw http.ClientException('connection reset');
    if (res.statusCode >= 400 && res.statusCode < 500 && r.url.path.startsWith('/v1/commands/')) {
      final b = res.headers['content-type'] == 'application/json' ? jsonDecode(res.body) : null;
      lastRefusal = b is Map ? '${b['message']}' : res.body;
      refusalCodes.add(b is Map ? '${b['error']}' : '${res.statusCode}');
      refusedSteps['${(jsonDecode(r.body) as Map)['step_id']}'] = refusalCodes.last;
    }
    return res;
  }

  /// [inner]: a lookup the fake server makes for itself (/v1/scan over /v1/locations and /v1/items) — not a request
  /// of the app: not in [calls], no latency, no fault of the network.
  Future<http.Response> _handle(http.Request r, {bool inner = false}) async {
    if (!inner) calls.add('${r.method} ${r.url.path}');
    if (r.url.path.startsWith('/v1/commands/')) _lastSent['${(jsonDecode(r.body) as Map)['step_id']}'] = r;
    if (latency > Duration.zero && !inner) await Future<void>.delayed(latency);
    final fail = inner ? null : failNext;
    if (fail != null) {
      failNext = null;
      return http.Response(fail.$2, fail.$1);
    }
    final refuse = inner ? null : refuseNext;
    if (refuse != null && r.url.path == '/v1/commands/${refuse.$1}') {
      refuseNext = null;
      return _refuse(refuse.$2, refuse.$3);
    }
    if (loseNextRequest && !inner && r.url.path.startsWith('/v1/commands/')) {
      loseNextRequest = false;
      throw http.ClientException('connection reset');
    }
    final token = (r.headers['Authorization'] ?? '').replaceFirst('Bearer ', '');
    final isDevice = token == deviceToken && !deviceRevoked;
    final isSession = session != null && token == session;
    if (!isDevice && !isSession) return _json(401, {'error': 'invalid_token', 'message': 'Neplatný token'});
    final told = r.headers['X-Stowmesh-Installation'];
    if (told != null && installation != null && told != installation) { // v22 A9
      return _json(401, {'error': 'other_installation', 'message': 'Server teraz pracuje s inou databázou — prihlás sa znova'});
    }
    final path = r.url.path;
    if (path == '/v1/app/latest') return _json(200, appOffer ?? {'version': null});
    if (path == '/v1/app/apk') {
      return appOffer == null ? _json(404, {'error': 'not_found', 'message': ''}) : http.Response.bytes(apk, 200);
    }
    if (!inner && '&'.allMatches(r.url.query).length >= 210) { // MAX_QUERY_PARAMS (review v20 A18)
      return _json(422, {'error': 'invalid_value', 'message': 'The query has more than 210 parameters'});
    }
    if (path.startsWith('/v1/commands/')) return _command(path.substring('/v1/commands/'.length), r);
    if (path.startsWith('/v1/work/count/')) {
      final id = int.parse(path.substring('/v1/work/count/'.length));
      final open = countRows.any((r) => r['count_location_id'] == id); // finished rounds still answer, like work.py
      final status = !open ? 'done' : (countStarted ? 'counting' : 'pending');
      return _json(200, {'count_location_id': id, 'status': status, 'check': countCheck, 'entries': entries,
        if (countCodes != null) 'codes': countCodes});
    }
    if (path == '/v1/work/putaway/hold') {
      // review v19 V5: the list only reads; taking a row holds its suggested place (here the suggestion of the list)
      final id = (jsonDecode(r.body) as Map)['stock_id'] as int;
      final s = _stockAt({}).where((x) => x['stock_id'] == id).firstOrNull;
      if (s == null) return _json(404, {'error': 'not_found', 'message': 'Zásoba $id nie je'});
      holds.add(id);
      final place = s['place_code'] == 'RAMPA' ? null : locations[s['place_code']]!['location_id'] as int;
      final sug = holdAnswer ?? _suggestion(s['item_id'] as int, place);
      return _json(200, {'stock_id': id, 'suggestion': {...sug, 'held': sug['rule'] == 'empty_near'}});
    }
    if (path == '/v1/inbound-orders') {
      lastInboundQuery = {for (final e in r.url.queryParametersAll.entries) e.key: e.value.join(',')};
      final returns = lastInboundQuery['kind'] == 'customer_return';
      return _json(200, {'rows': returns ? returnOrders : inboundOrders, 'next_after_id': null});
    }
    if (path.startsWith('/v1/inbound-orders/')) {
      final id = int.parse(path.substring('/v1/inbound-orders/'.length));
      final ret = [...returnOrders, ...closedReturns].where((o) => o['order_id'] == id).firstOrNull;
      if (ret != null) return _json(200, {...ret, 'lines': returnLines[id], 'parts': []});
      final order = [...inboundOrders, ...closedInbound].firstWhere((o) => o['order_id'] == id);
      return _json(200, {
        ...order, 'lines': inboundLines, 'parts': [],
        'receiving_places': ['RAMPA'], 'quarantine_places': ['KARANTENA'],
        if (inboundCodes != null) 'codes': inboundCodes,
      });
    }
    if (path == '/v1/return-reasons') return _json(200, {'rows': returnReasons});
    if (path == '/v1/issue-reasons') return _json(200, {'rows': issueReasons});
    if (path == '/v1/projects') return _json(200, {'rows': projects});
    if (path == '/v1/zones') return _json(200, {'rows': zones});
    if (path == '/v1/users') {
      return _json(200, {
        'rows': users,
        'roles_assignable': [
          'picker',
          'receiver',
          'counter',
          'packer',
          'supervisor',
          'office',
          'lender',
          'locations',
          'admin',
        ],
        'me': userId,
      });
    }
    if (path.startsWith('/v1/users/') && path.endsWith('/pin')) {
      final login = path.substring('/v1/users/'.length, path.length - '/pin'.length);
      final pin = (jsonDecode(r.body) as Map<String, dynamic>)['pin'] as String;
      if (!RegExp(r'^\d+$').hasMatch(pin)) return _json(422, {'error': 'bad_pin', 'message': 'PIN sú iba číslice'});
      pins[login] = pin;
      return _json(200, {'login': login, 'pin_set': true});
    }
    if (path == '/v1/borrowers') {
      final ident = r.url.queryParameters['ident']?.toUpperCase();
      return _json(200, {
        'rows': [
          for (final b in borrowers)
            if (ident == null || b['ident'] == ident) b,
        ],
      });
    }
    if (path == '/v1/loans') return _json(200, {'rows': loans, 'next_after_id': null});
    for (final x in pickRows) {
      orderLines.putIfAbsent(x['task_id'] as int, () => {...x}); // the lines as first offered (V-O3)
    }
    if (path.startsWith('/v1/outbound-orders/')) return _json(200, _orderJson(int.parse(path.split('/').last)));
    final itemPath = RegExp(r'^/v1/items/(\d+)(?:/images/(\d+))?$').firstMatch(path);
    if (itemPath != null) {
      final it = itemDetails[int.parse(itemPath[1]!)];
      if (it == null) return _json(404, {'error': 'not_found', 'message': 'Artikel neexistuje'});
      if (itemPath[2] == null) return _json(200, it);
      return http.Response.bytes(onePixelPng, 200, headers: {'content-type': 'image/png'});
    }
    if (path.startsWith('/v1/parcels/')) {
      final p = parcels[path.substring('/v1/parcels/'.length)];
      return p == null ? _json(404, {'error': 'not_found', 'message': 'Balík neexistuje'}) : _json(200, p);
    }
    switch (path) {
      case '/v1/auth/me':
        return isDevice
            ? _json(200, {'device_id': 1, 'user_id': null, 'roles': [], 'commands': []})
            : _json(200, {
                'device_id': 1,
                'user_id': userId,
                'session_id': 9,
                'roles': userRoles,
                'commands': userCommands,
                'installation': ?installation,
                if (stepItem) 'step_item': true,
                if (toldSettled) 'told_settled': true,
                'user': userId == 5
                    ? {'login': 'jano', 'display_name': 'Ján', 'lang': userLang}
                    : {'login': 'fero', 'display_name': 'Fero', 'lang': userLang},
                'ui_events': ?uiEvents,
                'prefs': prefs,
                'receipt_locations': receiptLocations,
                'tag_patterns': tagPatterns,
                'offline': ?offline,
                'warehouse_ids': ?warehouseIds,
                'batch_move': ?batchMove,
                'server_commit': 'c8e9bd2',
              });
      case '/v1/ui-events':
        final b = jsonDecode(r.body) as Map<String, dynamic>;
        uiBatches.add(b);
        return _json(200, {'accepted': (b['events'] as List).length, 'enabled': uiEvents ?? false});
      case '/v1/auth/me/lang':
        if (!isSession) return _json(403, {'error': 'session_required', 'message': 'Iba prihlásený človek'});
        userLang = (jsonDecode(r.body) as Map<String, dynamic>)['lang'] as String?;
        return _json(200, {'lang': userLang});
      case '/v1/auth/me/prefs':
        if (!isSession) return _json(403, {'error': 'session_required', 'message': 'Iba prihlásený človek'});
        if (prefsDown) return _json(503, {'error': 'unavailable', 'message': 'Databáza nedostupná'});
        prefs = jsonDecode(r.body) as Map<String, dynamic>;
        return _json(200, {'prefs': prefs});
      case '/v1/auth/login':
        final b = jsonDecode(r.body) as Map<String, dynamic>;
        logins.add(b);
        if ((b['login'] != 'jano' && b['login'] != 'fero' && b['badge'] != 'CARD-JANO') || b['pin'] != '1234') {
          return _json(401, {'error': 'bad_login', 'message': 'Nesprávne meno alebo PIN'});
        }
        session = 'sess-${calls.length}';
        userId = b['login'] == 'fero' ? 6 : 5;
        return _json(200, {
          'token': session,
          'session_id': 9,
          'roles': ['picker'],
          'user': {'id': userId},
          if (idleMinutes != null) 'idle_minutes': idleMinutes,
        });
      case '/v1/auth/logout':
        session = null;
        loggedOut = true;
        return _json(200, {'ended': true});
      case '/v1/work/pick':
        lastPickQuery = r.url.queryParameters;
        final ofOrder = r.url.queryParameters['order_id'];
        final ofArea = r.url.queryParameters['pick_area'];
        final rows = [
          for (final x in pickRows)
            if (!strictFilters || ofOrder == null || '${x['order_id']}' == ofOrder)
              // a part of the order (V-D2): only the rows of its area, when the rows say their area
              if (!strictFilters || ofArea == null || !x.containsKey('pick_area') || (x['pick_area'] ?? '') == ofArea)
                x,
        ];
        return _json(200, {
          'rows': rows,
          if (pickCodes != null) 'codes': pickCodes,
          // like the server: places of the whole document when asked for one document
          if (ofOrder != null) ...{
            'places': {'done': placesDone, 'total': placesDone + rows.length},
            'note': orderNotes[int.tryParse(r.url.queryParameters['order_id']!)],
            if (partsLeft != null) 'parts': partsLeft, // V-D4: the other parts of the order
            // like the server: the newest open parcel of the document goes on after a return to it
            'parcel': [
              for (final p in parcels.values)
                if ('${p['outbound_order_id']}' == r.url.queryParameters['order_id'] &&
                    p['status'] == 'open' &&
                    (p['order_part_id'] == null || // V-D3: only the parcel of my part
                        (p['part_picker_id'] == userId &&
                            (p['pick_area'] ?? '') == (r.url.queryParameters['pick_area'] ?? ''))))
                  {'parcel_id': p['parcel_id'], 'sscc': p['sscc']},
            ].lastOrNull,
          },
        });
      case '/v1/work/pick/orders':
        if (orderRows != null) return _json(200, {'rows': orderRows}); // parts and help (V-D2, V-D5) as given
        final orders = <Object?, Map<String, Object?>>{};
        for (final x in pickRows) {
          docNos[x['order_id']] = x['erp_doc_no'];
          final o = orders.putIfAbsent(
            x['order_id'],
            () => {
              'order_id': x['order_id'], 'erp_doc_no': x['erp_doc_no'], 'first_place': x['place_code'],
              'places': 0, 'later': 0, 'mine': false, 'units': <Map<String, Object?>>[],
              'urgent': ((x['priority'] as int?) ?? 50) > 50, // like the server (V-L4)
            },
          );
          o['places'] = (o['places'] as int) + 1;
          if (x['later_at'] != null) o['later'] = (o['later'] as int) + 1;
          // like the server (V-L3): a document with my open parcel is mine, started, with the parcel
          final open = parcels.values
              .where((p) => p['outbound_order_id'] == x['order_id'] && p['status'] == 'open')
              .lastOrNull;
          if (open != null) {
            o['mine'] = true;
            o['open_parcel'] = open['sscc'];
          }
          final units = o['units'] as List<Map<String, Object?>>;
          final u = units.where((u) => u['uom'] == x['uom']).firstOrNull;
          final q = num.parse('${x['qty_to_pick']}');
          if (u == null) {
            units.add({'uom': x['uom'], 'qty': '$q'});
          } else {
            u['qty'] = '${num.parse('${u['qty']}') + q}';
          }
        }
        // like the server (test #70 R2): my picked document whose parcel is still open stays on top until it is closed
        final done = <Object?, Map<String, Object?>>{};
        for (final p in parcels.values) {
          final id = p['outbound_order_id'];
          if (p['status'] != 'open' || p['order_part_id'] != null || orders.containsKey(id)) continue;
          done[id] = {
            'order_id': id,
            'erp_doc_no': docNos[id] ?? '$id',
            'first_place': null,
            'places': 0,
            'later': 0,
            'mine': true,
            'units': <Object>[],
            'open_parcel': p['sscc'],
            'done': true,
          };
        }
        return _json(200, {
          'rows': [...done.values, ...orders.values],
        });
      case '/v1/work/run':
        return _json(200, {'run': runTaken && _runLive && !cartDropped ? _runJson() : null});
      case '/v1/work/merge':
        final at = r.url.queryParameters['location_id'];
        return _json(200, {'rows': at == null || at == '107' ? _mergeRows() : []});
      case '/v1/runs/12':
        return _json(200, {..._runJson(), if (pickCodes != null) 'codes': pickCodes});
      case '/v1/runs/12/sort':
        return _json(200, {'targets': _sortTargets(int.parse(r.url.queryParameters['item_id']!))});
      case '/v1/runs':
        return _json(200, {
          'rows': [
            if (runWaiting && !runTaken && pickRows.isNotEmpty) {'run_id': 12, 'status': 'open'},
          ],
        });
      case '/v1/scan': // the rule of stowmesh/api/scan.py (scan_rule.dart, the shared matrix) over the fake world
        final q = r.url.queryParameters;
        final code = q['code']!.trim();
        Future<Map<String, dynamic>> sub(String p, String c) async =>
            jsonDecode((await _handle(http.Request('GET', r.url.replace(path: p, queryParameters: {'code': c}))
                      ..headers.addAll(r.headers), inner: true))
                    .body)
                as Map<String, dynamic>;
        final world = ScanWorld(
          location: (c) async => (((await sub('/v1/locations', c))['rows'] as List).firstOrNull as Map<String, dynamic>?),
          items: (c) async => (await sub('/v1/items', c))['rows'] as List,
          codes: () => [...locations.keys, ...returnedTags.keys],
          issued: issuedTags.keys.toSet(),
          patterns: tagPatterns,
          gs1: matrixGs1, // #2 A11: the GS1 codes of tests/scan_matrix.json, read as the server reads them
        );
        final answer = await classifyScan(world, code, q['context'] ?? 'any');
        final asked = '${answer['code']}';
        return _json(200, {
          ...answer,
          'issued': answer['kind'] == 'tag' || answer['kind'] == 'new_tag' || answer['kind'] == 'unknown'
              ? (await sub('/v1/locations', asked))['issued']
              : null,
          if (q['borrower'] == 'true')
            'borrower': borrowers.where((b) => b['ident'] == code.toUpperCase()).firstOrNull,
          if (q['new_goods'] == 'true') 'new_goods_waiting': newGoods.where((g) => g['barcode'] == code).length,
        });
      case '/v1/scan/batch': // #2 A21: each code as /v1/scan, in the order asked, a repeated code once
        final q = r.url.queryParametersAll;
        final rows = <Map<String, dynamic>>[];
        for (final c in {for (final x in q['code']!) x.trim()}) {
          final one = await _handle(
              http.Request('GET', r.url.replace(path: '/v1/scan', queryParameters: {
                'code': c,
                'context': q['context']?.first ?? 'any',
              }))
                ..headers.addAll(r.headers),
              inner: true);
          rows.add({'asked': c, ...jsonDecode(one.body) as Map<String, dynamic>});
        }
        return _json(200, {'rows': rows});
      case '/v1/sync/steps': // review run 256: which steps the server has written (like api/scan.py sync_steps)
        syncStepsAsked++;
        final ids = r.url.queryParametersAll['step_id'] ?? const [];
        if (ids.isEmpty || ids.length > 200) return _json(422, {'error': 'invalid_request', 'message': 'step_id'});
        return _json(200, {
          'written': [for (final s in ids.toSet()) if (_steps.containsKey(s) || officeSettled.contains(s)) s],
          if (r.url.queryParameters['results'] == 'true')
            'results': {
              for (final s in ids.toSet())
                if (officeSettled.contains(s)) s: {'status': 'settled'} else if (_steps.containsKey(s)) s: {..._steps[s]!},
            },
        });
      case '/v1/sync/codes': // B2 chapter 5: the plain answers of /v1/scan for [syncCodes], in 64 parts
        final codes = syncCodes;
        if (codes == null) return _json(404, {'error': 'not_found', 'message': ''});
        final parts = <int, List<List<Object?>>>{};
        for (final c in codes) {
          final one = jsonDecode((await _handle(
                    http.Request('GET', r.url.replace(path: '/v1/scan', queryParameters: {'code': c}))
                      ..headers.addAll(r.headers),
                    inner: true))
                .body) as Map<String, dynamic>;
          final m = one['matches'] as List;
          if (m.length != 1 || one['suggested'] != null || one['adopt'] == true || one['other_warehouse'] == true) continue;
          final kind = '${one['kind']}';
          parts.putIfAbsent(c.codeUnits.fold<int>(0, (a, b) => a + b) % 64, () => []).add([
            c,
            one['code'],
            kind,
            one['warehouses'] ?? [1],
            kind == 'item'
                ? [for (final i in (one['items'] as List).cast<Map>()) [for (final k in _itemColumns) i[k]]]
                : [for (final k in _locationColumns) (one['location'] as Map)[k]],
          ]);
        }
        String hash(int b) => parts[b] == null ? '' : '${jsonEncode(parts[b]).hashCode}';
        final want = [for (final b in r.url.queryParametersAll['bucket'] ?? const <String>[]) int.parse(b)];
        syncAsked.add(want);
        if (want.isEmpty) return _json(200, {'warehouse_id': 1, 'buckets': [for (var b = 0; b < 64; b++) hash(b)]});
        return _json(200, {
          'warehouse_id': 1,
          'location_columns': _locationColumns,
          'item_columns': _itemColumns,
          'parts': {for (final b in want) '$b': {'hash': hash(b), 'rows': parts[b] ?? const []}},
        });
      case '/v1/locations':
        final asked = r.url.queryParameters['code']!;
        bool known(String c) => locations.containsKey(c) || issuedTags.containsKey(c) || returnedTags.containsKey(c);
        // typed by hand: the letter O for a zero (the server tries every O/0, I/1 swap)
        final fixed = asked.replaceAll('O', '0');
        final code = !known(asked) && r.url.queryParameters['typed'] == 'true' && known(fixed) ? fixed : asked;
        final back = returnedTags[code];
        final loc =
            locations[code] ??
            (back == null
                ? null
                : {
                    'location_id': 900,
                    'kind': 'tag',
                    'tag_item_id': 42,
                    'tag_sku': back['sku'],
                    'tag_item_name': back['name'],
                    'tag_uom': back['uom'],
                    'parent_id': back['parent_id'],
                  });
        final moved = tagParents[code];
        return _json(200, {
          'rows': [
            if (loc != null)
              {
                ...loc,
                'code': code,
                if (moved != null) ...{'parent_id': moved, 'parent_code': _codeOf(moved)},
              },
          ],
          'code': code,
          'corrected_from': code == asked ? null : asked,
          'issued': back == null ? issuedTags[code] : null,
        });
      case '/v1/work/putaway/count': // the home tile: only the count (review v19 V5, #2 A4)
        return _json(200, {'total': _moveTotal(r.url.queryParameters['location_id'])});
      case '/v1/work/putaway':
        return _json(200, {
          'rows': _moveRows(r.url.queryParameters['location_id'], r.url.queryParametersAll['item_id'] ?? const []),
          if ((r.url.queryParametersAll['item_id'] ?? const []).isEmpty)
            'total': _moveTotal(r.url.queryParameters['location_id']),
          if (putawayCodes != null) 'codes': putawayCodes,
        });
      case '/v1/work/putaway-carts':
        final onCart = {for (final s in _stockAt({'location_code': 'VOZ-01'})) s['item_id']};
        return _json(200, {
          'rows': [
            if (onCart.isNotEmpty)
              {'cart_location_id': 112, 'cart_code': 'VOZ-01', 'warehouse_id': 1, 'item_count': onCart.length},
          ],
        });
      case '/v1/stock':
        return _json(200, {
          'rows': [
            for (final s in _stockAt(r.url.queryParameters)) {...s, 'place_id': locations[s['place_code']]!['location_id']},
          ],
          'next_after_id': null,
        });
      case '/v1/items':
        final id = items[r.url.queryParameters['code']];
        return _json(200, {
          'rows': [
            if (id != null)
              {
                'item_id': id,
                'sku': id == 40 ? 'BRZ-100' : 'FIL-200',
                'name': id == 40 ? 'Brzdové platničky' : 'Olejový filter',
                'uom': 'ks',
                'tag_tracked': id == 41,
              }, // filters are kept on tags: received piece by piece
          ],
        });
      case '/v1/items/search':
        final code = r.url.queryParameters['code']!;
        final id = items[code];
        if (id != null) {
          return _json(200, {
            'rows': [_itemRow(id, code == 'BRZ-100' ? 'sku' : 'barcode')],
          });
        }
        final other = otherCodes[code.toUpperCase().replaceAll(RegExp(r'[\s\-./]'), '')];
        return _json(200, {
          'rows': [
            if (other != null)
              for (final i in other.$2) _itemRow(i, other.$1),
          ],
        });
      case '/v1/short-reasons':
        shortReasonReads++;
        return _json(200, {'rows': shortReasons});
      case '/v1/movements':
        final q = r.url.queryParameters;
        if (q['item_id'] == null && q['location_id'] == null) {
          return _json(422, {'error': 'invalid_request', 'message': 'Zadajte item_id alebo location_id'});
        }
        return _json(200, {
          'rows': [
            for (final m in movements)
              if ((q['item_id'] == null || '${m['item_id']}' == q['item_id']) &&
                  (q['location_id'] == null ||
                      '${m['from_location_id']}' == q['location_id'] ||
                      '${m['to_location_id']}' == q['location_id']))
                m,
          ].take(int.parse(q['limit'] ?? '100')).toList(),
        });
      case '/v1/work/count':
        return _json(200, {'rows': countRows});
      case '/v1/work/parcel-checks':
        return _json(200, {'rows': parcelChecks});
      case '/v1/work/my-history':
        lastHistoryQuery = r.url.queryParameters;
        return _json(200, {'rows': history, 'more': false});
      case '/v1/new-goods': // Z86: rows of the queue with this barcode
        final bc = r.url.queryParameters['barcode'];
        return _json(200, {
          'rows': [
            for (final g in newGoods)
              if (bc == null || g['barcode'] == bc) g,
          ],
        });
    }
    return _json(404, {'error': 'not_found', 'message': path});
  }

  /// The commands of the real server: fields, required ones and those of the lines (tests/test_app_contract.py writes it).
  static final _contract =
      jsonDecode(File('test/contract/server_commands.json').readAsStringSync()) as Map<String, dynamic>;

  /// 422 like the request model of the real server: an unknown field, a missing one, a time that is not one.
  http.Response? _badRequest(String name, Map<String, dynamic> b) {
    final model = _contract[name] as Map<String, dynamic>?;
    if (model == null) return _json(404, {'error': 'not_found', 'message': '/v1/commands/$name'});
    List<String> wrong(Map<String, dynamic> m, Map<String, dynamic> x, String at) => [
          for (final k in x.keys)
            if (!(m['fields'] as List).contains(k)) '$at$k: Extra inputs are not permitted',
          for (final k in m['required'] as List)
            if (x[k] == null) '$at$k: Field required',
        ];
    final bad = [
      ...wrong(model, b, ''),
      if (!stepItem && b.containsKey('step_item_id')) 'step_item_id: Extra inputs are not permitted',
      if (!toldSettled && b.containsKey('told_settled')) 'told_settled: Extra inputs are not permitted',
      for (final MapEntry(key: f, value: m) in (model['lines'] as Map<String, dynamic>).entries)
        if (b[f] is List)
          for (final x in b[f] as List)
            if (x is Map<String, dynamic>) ...wrong(m as Map<String, dynamic>, x, '$f.'),
      if (b['client_time'] != null && DateTime.tryParse('${b['client_time']}') == null) 'client_time: invalid datetime',
    ];
    if (bad.isEmpty) return null;
    refused++;
    badRequests.add('$name: ${bad.join(', ')}');
    return _json(422, {'error': 'invalid_request', 'message': 'Invalid request ${bad.join(', ')}'});
  }

  /// The roles of the person as the real server has them: who may one of [userCommands] may also what every role with
  /// that command may (a picker answers "is the place empty?").
  bool _may(String name) {
    List roles(String k) => (_contract[k] as Map<String, dynamic>?)?['roles'] as List? ?? const [];
    return userCommands.any((k) => k == name || (roles(k).isNotEmpty && roles(k).every(roles(name).contains)));
  }

  final dropped = <String, Map<String, dynamic>>{}; // step id -> what the scanner told of the step it dropped
  final badRequests = <String>[]; // what _badRequest refused: a fault of the app, never of the person

  /// Z93 A3: a code of the label shape nobody has used yet becomes a tag only with adopt = true.
  http.Response? _notAdopted(String name, Map<String, dynamic> b) {
    for (final x in [b, for (final f in const ['receipt_lines']) ...?(b[f] as List?)?.cast<Map<String, dynamic>>()]) {
      final code = '${x['tag_code'] ?? ''}'.toUpperCase();
      if (code.isEmpty || x['adopt'] == true || !tagPatterns.any((p) => RegExp('^(?:$p)\$').hasMatch(code))) continue;
      if (locations.containsKey(code) || issuedTags.containsKey(code) || returnedTags.containsKey(code) ||
          receivedTags.containsKey(code) || adopted.contains(code)) {
        continue;
      }
      if (!(_contract[name]['fields'] as List).contains('adopt') && b['receipt_lines'] == null) continue;
      return _refuse('adopt_needed', '$code ešte nie je nálepka skladu — potvrď ju ako novú nálepku');
    }
    return null;
  }

  /// A colleague with his own scanner and the network: what he moves is written at once. Steps of this device scanned
  /// before it and sent later are late (Z101), judged by their client_time like on the real server.
  final colleagueMoved = <(int, int), DateTime>{}; // (location id, item id) -> when
  final colleagueCarried = <String, DateTime>{}; // tag code -> when
  void colleagueTakes(int stockId, num qty, String to) {
    final s = stock.firstWhere((x) => x['stock_id'] == stockId);
    final item = s['item_id'] as int, target = locations[to]!['location_id'] as int, now = DateTime.now();
    if (s['location_kind'] == 'tag') {
      tagParents['${s['location_code']}'] = target;
      colleagueCarried['${s['location_code']}'] = now;
      s['place_code'] = to;
      return;
    }
    s['qty'] = '${num.parse('${s['qty']}') - qty}';
    stock.add(stockRow(400 + stock.length, item, to, to, '$qty'));
    colleagueMoved[(s['location_id'] as int, item)] = colleagueMoved[(target, item)] = now;
  }

  /// The colleague helps on the order: he picks [qty] of the task into his own parcel, written at once.
  final colleaguePicked = <int, num>{}; // task id -> pieces
  int pickReads = 0; // lists of tasks delivered to the app (GET /v1/work/pick)
  void colleaguePicks(int taskId, num qty) {
    final row = pickRows.firstWhere((x) => x['task_id'] == taskId);
    final left = num.parse('${row['qty_to_pick']}') - qty;
    colleaguePicked[taskId] = (colleaguePicked[taskId] ?? 0) + qty;
    if (left > 0) {
      row['qty_to_pick'] = '$left';
    } else {
      pickRows.remove(row);
    }
  }

  static bool _before(Object? clientTime, DateTime? moved) =>
      moved != null && clientTime != null && DateTime.parse('$clientTime').isBefore(moved);

  final ramps = <int>[]; // calls.length when the list of the ramp was delivered to the app (GET /v1/work/putaway)

  final adopted = <String>{}; // codes confirmed as new labels (adopt = true)

  Future<http.Response> _command(String name, http.Request r) async {
    final b = jsonDecode(r.body) as Map<String, dynamic>;
    final bad = _badRequest(name, b);
    if (bad != null) return bad;
    if (!_may(name)) {
      refused++;
      return _json(403, {'error': 'forbidden', 'message': 'Na príkaz $name nemáš rolu'});
    }
    final step = b['step_id'] as String;
    // the request model of the real API (stowmesh/api/commands.py): at most 100 lines (review v17 S4)
    for (final f in const ['receipt_lines', 'issue_lines']) {
      if (b[f] is List && (b[f] as List).length > 100) {
        refused++;
        return _json(422, {'error': 'invalid_request', 'message': 'Invalid request',
          'fields': [{'field': f, 'message': 'List should have at most 100 items'}]});
      }
    }
    if (name == 'drop_refused_step') { // Z108: told by the queue, no work of the person
      final id = b['dropped_step'] as String, written = _steps.containsKey(id);
      if (!written) dropped[id] = b;
      if (officeSettled.contains(id)) return _json(200, {'status': 'settled'});
      return _json(200, {'status': written ? 'written' : 'dropped'});
    }
    if (officeSettled.contains(step)) return _refuse('step_settled', 'Kancelária tento krok už vybavila — znova sa nezapíše');
    if (dropped.containsKey(step)) return _refuse('step_dropped', 'Krok bol na čítačke zahodený — nezapíše sa');
    final done = _steps[step];
    (done != null && !identical(_lastSent[step], r) ? lateCopies : commands).add({'command': name, ...b});
    if (done != null) {
      // like the real server: the same step id with other data is an error, not the stored answer
      final first = commands.firstWhere((c) => c['step_id'] == step);
      String body(Map<String, dynamic> c) => jsonEncode({...c}..remove('client_time')..remove('step_item_id'));
      if (body(first) != body({'command': name, ...b})) {
        refused++;
        return _json(409, {'error': 'step_conflict', 'message': 'Krok $step už bol použitý s inými údajmi'});
      }
      return _json(200, {...done, 'replayed': true});
    }
    final label = _notAdopted(name, b);
    if (label != null) return label;
    Map<String, dynamic> result;
    switch (name) {
      case 'finish_parcel_check':
        result = _parcelCheck(b);
      case 'take_next_run':
        if ((runTaken || runWaiting) && pickRows.isNotEmpty) {
          result = {'run_id': 12, 'taken': !runTaken, 'method': 'cluster', 'tasks_left': pickRows.length};
          runTaken = true;
        } else {
          result = {'run_id': null, 'reason': 'empty'};
        }
      case 'start_run':
        cartCode = b['cart_code'] as String?;
        result = {'run_id': b['run_id'], 'status': 'in_progress', 'cart_code': cartCode};
      case 'collect_stop':
        final rows = [
          for (final x in pickRows)
            if (x['item_id'] == b['item_id'] &&
                (b['tag_code'] != null ? x['location_code'] == b['tag_code'] : x['location_id'] == b['location_id']))
              x,
        ];
        if (rows.any((x) => x['location_kind'] == 'tag') && b['tag_code'] == null) {
          // the rule of the server: goods on a tag are taken only by the scan of the tag
          return _json(409, {'error': 'tag_required', 'message': 'Naskenujte nálepku', 'data': {}});
        }
        pickRows.removeWhere(rows.contains);
        onCart.addAll(rows);
        result = {'run_id': b['run_id'], 'item_id': b['item_id'], 'qty': b['qty']};
      case 'sort_item':
        final p = parcels.values.firstWhere((x) => x['parcel_id'] == b['parcel_id']);
        final row = onCart
            .where((x) => x['item_id'] == b['item_id'] && x['order_id'] == p['outbound_order_id'])
            .firstOrNull;
        if (row == null || p['status'] != 'open') { // carts.sort_item: only into an open parcel
          return _json(409, {
            'error': 'wrong_parcel',
            'message': 'Tento artikel do tohto balíka nepatrí',
            'data': {'targets': _sortTargets(b['item_id'] as int)},
          });
        }
        onCart.remove(row);
        p['units'] = ((p['units'] as num?) ?? 0) + num.parse('${b['qty']}');
        result = {'run_id': b['run_id'], 'order_id': row['order_id'], 'slot_no': row['slot_no'], 'qty': b['qty']};
      case 'drop_cart':
        if (b['location_id'] != 107) {
          return _json(409, {
            'error': 'wrong_location',
            'message': 'Vozík patrí na iné miesto',
            'data': {'location_id': 107},
          });
        }
        cartDropped = true;
        for (final o in mergeOrders) {
          for (final p in o['parts'] as List) {
            if ((p as Map)['cart_code'] == cartCode) p['ready'] = true;
          }
        }
        result = {'run_id': b['run_id'], 'location_id': 107};
      case 'merge_order':
        final resp = _merge(b);
        if (resp.statusCode != 200) return resp;
        result = jsonDecode(resp.body) as Map<String, dynamic>;
      case 'leave_run':
        runTaken = false;
        result = {'run_id': b['run_id'], 'status': 'open'};
      case 'open_parcel':
        // like the server: V-B5 the label of a cancelled parcel is used again; V-B3 one open parcel of
        // the document when the reader asks for it (close_open false = refuse, true = close the open one first)
        final old = parcels[b['sscc']];
        if (old != null && old['status'] != 'cancelled') {
          refused++;
          return _json(409, {'error': 'duplicate_sscc', 'message': 'Balík s kódom ${b['sscc']} už existuje'});
        }
        final area = b['pick_area'] as String?; // a part of the order: one open parcel per part (V-D3)
        final still = _oneOpen(b['order_id'], b['close_open'] as bool?, null, area: area);
        if (still != null) return still;
        if (old != null) {
          old['outbound_order_id'] = b['order_id'];
          old['status'] = 'open';
          old['units'] = 0;
          result = {'parcel_id': old['parcel_id'], 'reused': true};
        } else {
          final id = 50 + parcels.length;
          parcels[b['sscc'] as String] = {
            'parcel_id': id, 'sscc': b['sscc'], 'outbound_order_id': b['order_id'], 'status': 'open',
            'customer': customers[b['order_id']], 'erp_doc_no': docNos[b['order_id']], // like GET /v1/parcels
            if (area != null) ...{
              'order_part_id': 800 + area.codeUnits.fold(0, (a, c) => a + c),
              'pick_area': area.isEmpty ? null : area,
              'part_picker_id': userId,
            },
          };
          result = {'parcel_id': id};
        }
      case 'reopen_parcel':
        final p = parcels.values.where((x) => x['parcel_id'] == b['parcel_id']).firstOrNull;
        if (p == null || p['status'] != 'closed') {
          refused++;
          return _json(409, {'error': 'bad_state', 'message': 'Balík je ${p?['status']}'});
        }
        final still = _oneOpen(p['outbound_order_id'], b['close_open'] as bool?, p['parcel_id']);
        if (still != null) return still;
        p['status'] = 'open';
        result = {'parcel_id': p['parcel_id'], 'status': 'open'};
      case 'pick':
        final task = pickRows.where((x) => x['task_id'] == b['task_id']).firstOrNull;
        if (task == null) {
          refused++;
          return _json(409, {'error': 'task_closed', 'message': 'Úloha je už uzavretá'});
        }
        final tag = b['tag_code'] as String?;
        if (tag != null) {
          final t = locations[tag];
          if (t == null) {
            refused++;
            return _json(409, {'error': 'unknown_tag', 'message': 'Nálepka $tag nie je v systéme'});
          }
          if (t['tag_item_id'] != task['item_id']) {
            refused++;
            return _json(409, {'error': 'wrong_item', 'message': 'Nálepka $tag patrí inému artiklu'});
          }
        }
        final parcelId = b['parcel_id'];
        if (parcelId != null &&
            !parcels.values.any(
              (p) => p['parcel_id'] == parcelId && p['status'] == 'open' && p['outbound_order_id'] == task['order_id'],
            )) {
          refused++;
          return _json(409, {'error': 'bad_parcel', 'message': 'Balík nie je otvorený balík tejto výdajky'});
        }
        final at = b['location_id'];
        if (itemPlaces != null && at != null && !(itemPlaces![task['item_id']]?.contains(at) ?? false)) {
          refused++;
          return _json(409, {
            'error': 'insufficient_stock',
            'message': 'Na naskenovanom mieste systém tento artikel neeviduje',
          });
        }
        if (replanFirstPick) {
          replanFirstPick = false;
          return _json(202, {
            'status': 'pending_replan',
            'code': 'reserved_by_other',
            'replan_ids': [77],
          });
        }
        if (expireFirstPick) {
          expireFirstPick = false;
          pickRows[0] = {...pickRows[0], 'location_id': 102, 'place_code': 'B-05-01', 'location_code': 'B-05-01'};
          return _json(202, {
            'status': 'pending_replan',
            'code': 'expired',
            'replan_ids': [78],
            'message': 'Dávka na tomto mieste je po dátume spotreby',
          });
        }
        final rest = num.parse('${task['qty_to_pick']}');
        final q = num.parse('${b['qty']}');
        if (itemPlaces != null && q > rest) {
          refused++;
          return _json(409, {
            'error': 'over_pick',
            'message': 'Z tohto miesta vezmi najviac $rest, nie $q',
            'data': {'rest': '$rest'},
          });
        }
        picks++;
        pickedQty[task['task_id'] as int] = (pickedQty[task['task_id']] ?? 0) + q;
        if (parcelId != null) {
          final p = parcels.values.firstWhere((x) => x['parcel_id'] == parcelId);
          p['units'] = ((p['units'] as num?) ?? 0) + q;
          final content = (p['content'] as List<Map<String, Object?>>?) ?? (p['content'] = <Map<String, Object?>>[]);
          final c = content.where((s) => s['item_id'] == task['item_id']).firstOrNull;
          if (c == null) {
            content.add({
              'stock_id': 900 + content.length,
              'item_id': task['item_id'],
              'sku': task['sku'],
              'item_name': task['item_name'],
              'uom': task['uom'],
              'qty': '$q',
            });
          } else {
            c['qty'] = '${num.parse('${c['qty']}') + q}';
          }
        }
        if (itemPlaces != null && q < rest) {
          task['qty_to_pick'] = '${rest - q}'; // a part: the rest stays to pick
        } else {
          pickRows.removeWhere((x) => x['task_id'] == b['task_id']);
          placesDone++;
        }
        result = {'task_id': b['task_id'], 'task_status': 'done', 'ask': ?askAfterPick};
      case 'pick_short' || 'pick_later' when !pickRows.any((x) => x['task_id'] == b['task_id']):
        refused++;
        return _json(409, {'error': 'task_closed', 'message': 'Úloha je už uzavretá'});
      case 'pick_short':
        shortTasks.add(b['task_id'] as int);
        pickRows.removeWhere((x) => x['task_id'] == b['task_id']);
        placesDone++;
        result = {'task_id': b['task_id'], 'short': '2.000'};
      case 'pick_later':
        final i = pickRows.indexWhere((x) => x['task_id'] == b['task_id']);
        pickRows.add(pickRows.removeAt(i));
        result = {'task_id': b['task_id'], 'later_by': 1};
      case 'close_parcel':
        final p = parcels.values.where((x) => x['parcel_id'] == b['parcel_id']).firstOrNull;
        if (p == null || p['status'] != 'open') {
          refused++;
          return _json(409, {'error': 'bad_parcel', 'message': 'Balík nie je otvorený balík tejto výdajky'});
        }
        // like the server: an empty parcel is cancelled, not closed (the whole document "not found")
        final empty = ((p['units'] as num?) ?? 0) == 0;
        p['status'] = empty ? 'cancelled' : 'closed';
        result = {'parcel_id': b['parcel_id'], 'status': p['status']};
      case 'mark_full':
        fullPlaces.add((b['location_id'] as int, b['item_id'] as int));
        result = {'location_id': b['location_id'], 'item_id': b['item_id'], 'qty_at_mark': '6.000'};
      case 'putaway':
        final s = stock.firstWhere((x) => x['stock_id'] == b['stock_id']);
        final left = num.parse('${s['qty']}') - num.parse('${b['qty']}');
        if (left < 0) return _json(409, {'error': 'insufficient_stock', 'message': 'Na lokácii je málo'});
        s['qty'] = '$left';
        if (b['to_location_id'] == 112 || moveToPlaces) {
          // onto the cart (Z92): goods on it are a source of the next move
          final to = _codeOf(b['to_location_id'] as int);
          stock.add(stockRow(400 + stock.length, s['item_id'] as int, to, to, '${b['qty']}'));
          rowsMade[stock.last['stock_id'] as int] = '${b['step_id']}';
        }
        result = {'from_stock_id': s['stock_id'], 'to_location_id': b['to_location_id'], 'qty': b['qty']};
      case 'receive':
        final cond = b['condition'] ?? 'sellable';
        if (cond != 'sellable' && cond != 'damaged') {
          return _refuse('bad_condition', 'Stav tovaru je sellable alebo damaged');
        }
        final no = _receiveRefusal(b);
        if (no != null) return no;
        final tag = b['tag_code'] as String?;
        // like the server (Z67): damaged only into quarantine - where the goods end up, an existing tag can lie elsewhere
        final where = tagPlaces[tag] ?? b['location_id'];
        if (cond == 'damaged' && where != 106) {
          return _refuse('quarantine_required', 'Poškodený tovar patrí do karantény');
        }
        if (tag != null) tagPlaces.putIfAbsent(tag, () => b['location_id'] as int);
        if (tag != null && locations[tag] == null) {
          receivedTags[tag] = _line(b['inbound_line_id'] as int)['item_id'] as int;
        }
        inboundOrders.firstWhere((o) => o['order_id'] == 7)['status'] = 'receiving';
        final q = num.parse('${b['qty']}');
        final stockId = 900 + receipts.length;
        receipts[stockId] = (b['inbound_line_id'] as int, q);
        _addReceived(b['inbound_line_id'] as int, q);
        final l = _line(b['inbound_line_id'] as int);
        result = {
          'stock_id': stockId,
          'qty_received': l['qty_received'],
          'line_status': l['status'],
          'condition': cond,
          'hold': cond == 'damaged' ? 'DAMAGED' : null,
        };
      case 'correct_receipt':
        final no = _undoRefusal(b);
        if (no != null) return no;
        undoneReceipts.add(b['stock_id'] as int);
        final (lineId, q) = receipts[b['stock_id']]!;
        if (_returnOf[b['stock_id']] case final id?) {
          final line = returnLines[id]!.firstWhere((l) => l['line_id'] == lineId);
          _addReturned(id, line, -q);
          result = {'qty_received': line['qty_received']};
        } else {
          _addReceived(lineId, -q);
          result = {'qty_received': _line(lineId)['qty_received']};
        }
      case 'create_return':
        final id = 70 + returnLines.length - 1; // a closed return keeps its number
        returnOrders.add({
          'order_id': id,
          'erp_doc_no': 'VR$id',
          'origin': 'wms',
          'orig_doc_no': b['orig_doc_no'],
          'kind': 'customer_return',
          'status': 'expected',
          'line_count': 0,
          'qty_expected': '0',
          'qty_received': '0',
        });
        returnLines[id] = [];
        result = {'order_id': id, 'erp_doc_no': 'VR$id', 'orig_doc_no': b['orig_doc_no']};
      case 'receive_return':
        final no = _returnRefusal(b);
        if (no != null) return no;
        result = _receiveReturn(b);
      case 'issue_stock' when (b['issue_lines'] as List).any((l) => l['location_id'] == 101 && l['item_id'] == 40):
        return _json(409, {
          'error': 'tag_required',
          'message': 'Artikel je tu na nálepke — naskenuj nálepku (TG0000000026)',
        });
      case 'capture_new_goods': // Z86, what new_goods.py refuses
        final photos = (b['photos'] as List? ?? const []);
        final waiting = newGoods.any((g) => b['barcode'] != null && g['barcode'] == b['barcode']);
        if (photos.isEmpty && !waiting) {
          return _refuse('photo_required', 'Odfoť tovar — bez fotky ho kancelária nespozná');
        }
        if (items.containsKey(b['barcode'])) return _refuse('known_item', 'Kód ${b['barcode']} už sklad pozná');
        final id = 70 + newGoods.length;
        newGoods.add({'new_goods_id': id, 'barcode': b['barcode'], 'tag_code': b['tag_code'], 'status': 'waiting'});
        result = {'new_goods_id': id, 'status': 'waiting', 'photos': photos.length};
      case 'receive_unexpected': // Z90, what new_goods.py refuses
        final q = num.tryParse('${b['qty']}') ?? 0;
        if (q <= 0) return _refuse('bad_qty', 'Počet musí byť väčší ako 0');
        if (b['location_id'] == null) return _refuse('bad_payload', 'Chýba miesto');
        if (ownMasterData) {
          result = {'new_goods_id': null, 'status': 'received', 'item_id': b['item_id'], 'qty': b['qty'],
              'location_id': b['location_id'], 'receipt_id': 60, 'receipt_no': 'PR60', 'tags': []};
        } else {
          final id = 70 + newGoods.length;
          newGoods.add({'new_goods_id': id, 'item_id': b['item_id'], 'tag_code': b['tag_code'], 'status': 'waiting'});
          result = {'new_goods_id': id, 'status': 'waiting', 'item_id': b['item_id'], 'qty': b['qty'],
              'location_id': b['location_id'], 'tag_code': b['tag_code'], 'receipt_id': b['inbound_order_id']};
        }
      case 'receive_free':
        final lines = (b['receipt_lines'] as List).cast<Map<String, dynamic>>();
        for (final l in lines) {
          // what free_receipt.py refuses
          final q = num.parse('${l['qty']}');
          if (q <= 0) return _refuse('bad_qty', 'Počet musí byť väčší ako 0');
          if (l['item_id'] == 41 && q != q.roundToDouble()) {
            return _refuse('bad_qty', 'Po kusoch sa prijíma celý počet kusov, nie $q');
          }
          if (l['item_id'] == 41 && l['tag_code'] != null) {
            return _refuse('bad_payload', 'Riadok po kusoch dostane nové nálepky — bez tag_code');
          }
          final holds = locations[l['tag_code']]?['tag_item_id'];
          if (holds != null && holds != l['item_id']) {
            return _refuse('wrong_item', 'Nálepka ${l['tag_code']} patrí inému artiklu');
          }
        }
        final count = lines.where((l) => l['item_id'] == 41).fold<num>(0, (s, l) => s + num.parse('${l['qty']}'));
        if (count > 1000) return _refuse('bad_qty', 'Po kusoch naraz najviac 1000 kusov, nie $count'); // MAX_PIECES
        final pieces = [
          for (final l in lines)
            if (l['item_id'] == 41)
              for (var i = 0; i < num.parse('${l['qty']}').toInt(); i++) 'TG00000005${'$i'.padLeft(2, '0')}',
        ];
        result = {'order_id': 60, 'erp_doc_no': 'PR60', 'erp_system_id': 2, 'lines': lines, 'tags': pieces};
      case 'issue_stock':
        result = {'issue_id': 31, 'issue_no': 'VY31', 'erp_system_id': 1, 'lines': b['issue_lines']};
      case 'lend':
        result = _lend(b);
      case 'return_loan':
        if (b['condition'] == 'damaged' && b['location_id'] != 106) {
          return _json(409, {'error': 'quarantine_required', 'message': 'Poškodená vec patrí do karantény'});
        }
        result = _returnLoan(b);
      case 'lose_loan':
        result = {..._returnLoan(b), 'issue_id': 32, 'issue_no': 'VY32'};
      case 'cancel_return':
        final order = returnOrders.where((o) => o['order_id'] == b['order_id']).firstOrNull;
        if (order == null || order['origin'] != 'wms' || order['status'] != 'expected') {
          return _refuse('bad_state', 'Na vratku sa už prijímalo — treba ju uzavrieť');
        }
        returnOrders.remove(order);
        closedReturns.add({...order, 'status': 'cancelled'});
        result = {'order_id': b['order_id'], 'status': 'cancelled'};
      case 'close_receipt' when returnLines.containsKey(b['order_id']):
        if (closedReturns.any((o) => o['order_id'] == b['order_id'])) {
          return _refuse('bad_state', 'Vratka ${b['order_id']} je closed');
        }
        final resp = _closeReturn(b);
        if (resp.statusCode != 200) return resp;
        result = jsonDecode(resp.body) as Map<String, dynamic>;
      case 'close_receipt':
        final resp = _closeReceipt(b);
        if (resp.statusCode != 200) return resp;
        result = jsonDecode(resp.body) as Map<String, dynamic>;
      case 'count_scan':
        final res = _countScan(b);
        if (res is http.Response) return res;
        result = res as Map<String, dynamic>;
      case 'finish_location':
        if (!countRows.any((r) => r['location_id'] == b['location_id'] && r['count_id'] == b['count_id'])) {
          return _refuse('not_found', 'Lokácia ${b['location_id']} nemá v inventúre ${b['count_id']} otvorené kolo');
        }
        final open = entries.where((e) => e['entered'] != true || e['needs_recount'] == true).toList();
        final todo = open.length;
        Map<String, Object?> item(Map<String, Object?> e) => {
          'item_id': e['item_id'],
          'sku': e['sku'],
          'tag_code': e['tag_code'],
        };
        String key(Map<String, Object?> e) => '${e['tag_code'] ?? e['item_id']}';
        var uncertain = <Map<String, Object?>>[];
        if (countCheck) {
          if (open.isNotEmpty && b['partial'] != true) {
            return _refuse('count_open', 'Nespočítané artikle: ${open.length}', {
              'items': [for (final e in open) item(e)],
            });
          }
          final counted = entries.where((e) => !open.contains(e)).toList();
          num exp(Map<String, Object?> e) => countExpected[key(e)] ?? 0;
          final differ = counted.where((e) => num.parse('${e['qty_counted']}') != exp(e)).toList();
          final unchecked = differ.where((e) => !countChecks.containsKey(key(e))).toList();
          if (unchecked.isNotEmpty) {
            return _refuse(
              'count_check',
              'Počet nesedí so stavom: ${[for (final e in unchecked) item(e)['sku']].join(', ')} — spočítaj ešte raz',
              {
                'items': [for (final e in unchecked) item(e)],
              },
            );
          }
          uncertain = [
            for (final e in differ)
              if (countChecks[key(e)] != num.parse('${e['qty_counted']}') && countChecks[key(e)] != exp(e)) item(e),
          ];
        }
        final round = countRows.firstWhere(
          (r) => r['location_id'] == b['location_id'] && r['count_id'] == b['count_id'],
        );
        countRows.remove(round);
        final skipped = countCheck && b['partial'] == true ? todo : 0;
        if (todo > 0 && skipped == 0) _recountRound(round);
        result = {
          'count_id': b['count_id'],
          'status': todo > 0 || uncertain.isNotEmpty ? 'incomplete' : 'done',
          'changes': [],
          'uncertain': uncertain,
          'skipped': skipped,
        };
      case 'tag_move':
        final to = b['to_location_id'] as int;
        final was = tagParents[b['tag_code']] ?? locations[b['tag_code']]?['parent_id'];
        if (was != to && _before(b['client_time'], colleagueCarried[b['tag_code']])) {
          result = {'moved': false, 'superseded': true};
          break;
        }
        tagParents[b['tag_code'] as String] = to;
        for (final s in stock.where((x) => x['location_code'] == b['tag_code'])) {
          s['place_code'] = _codeOf(to);
        }
        result = {'moved': was != to, 'to': to};
      case 'tag_return':
        final code = b['tag_code'] as String;
        final i = issuedTags[code];
        if (i == null || returnedTags.containsKey(code)) {
          return _json(409, {'error': 'not_issued', 'message': 'Nálepka $code nie je vydaná — nie je čo vrátiť'});
        }
        if (num.parse('${b['qty']}') > num.parse('${i['qty']}')) {
          return _json(409, {'error': 'bad_qty', 'message': 'Vrátiť sa dá najviac 10'});
        }
        returnedTags[code] = {'sku': i['sku'], 'name': i['name'], 'uom': i['uom'], 'parent_id': b['to_location_id']};
        tagParents[code] = b['to_location_id'] as int;
        result = {'tag_return_id': 1, 'tag_code': code, 'location_id': b['to_location_id'], 'qty': '${b['qty']}.000'};
      case 'create_location':
        final code = '${b['code']}'.toUpperCase();
        if (locations.containsKey(code) || createdLocations.contains(code)) {
          return _refuse('duplicate', 'Lokácia $code už existuje');
        }
        createdLocations.add(code);
        result = {
          'location_id': 500 + createdLocations.length,
          'code': code,
          'zone_code': b['zone_code'],
          'zone_created': !zones.any((z) => z['code'] == b['zone_code']),
        };
      case 'create_locations':
        final t = b['template'] as Map<String, dynamic>?;
        final codes = t == null
            ? (b['codes'] as List).cast<String>()
            : [
                for (final r in (t['racks'] as List))
                  for (var s = 1; s <= (t['sections'] as int == 0 ? 1 : t['sections'] as int); s++)
                    for (var p = 1; p <= (t['shelves'] as int); p++)
                      t['sections'] == 0 ? '$r-$p' : '$r-${'$s'.padLeft(2, '0')}-$p',
              ];
        final conflicts = [
          for (final c in codes)
            if (locations.containsKey(c) || createdLocations.contains(c)) {'code': c, 'error': 'duplicate'},
        ];
        if (b['preview'] == true) {
          result = {'codes': codes, 'conflicts': conflicts, 'created': 0, 'zone_code': b['zone_code']};
        } else if (conflicts.isNotEmpty) {
          return _refuse('duplicate', 'Lokácia ${conflicts.first['code']} už existuje');
        } else {
          createdLocations.addAll(codes);
          result = {'codes': codes, 'conflicts': [], 'created': codes.length, 'zone_code': b['zone_code']};
        }
      case 'save_user':
        final roles = List<String>.from(b['roles'] as List)..sort();
        final u = users.where((x) => x['login'] == b['login']).firstOrNull;
        if (u?['user_id'] == userId && (!roles.contains('admin') || b['is_active'] == false)) {
          return _refuse('own_admin', 'Vlastnú rolu admin si vziať ani sa vypnúť nemôžeš');
        }
        final row = u ?? {'user_id': 100 + users.length, 'login': b['login'], 'has_pin': false};
        row.addAll({'display_name': b['name'], 'roles': roles, 'is_active': b['is_active'] ?? true});
        if (u == null) users.add(row);
        result = {
          'user_id': row['user_id'],
          'login': b['login'],
          'created': u == null,
          'roles': roles,
          'is_active': row['is_active'],
        };
      default:
        result = {'ok': true};
    }
    _steps[step] = result;
    acceptedSteps.add(step);
    writtenAfter[step] = ramps.length;
    for (final x in [b, ...?(b['receipt_lines'] as List?)?.cast<Map<String, dynamic>>()]) {
      if (x['adopt'] == true) adopted.add('${x['tag_code']}'.toUpperCase());
    }
    if (loseNextAnswer) {
      loseNextAnswer = false;
      throw http.ClientException('connection reset');
    }
    final proxy = proxyNextAnswer;
    if (proxy != null) {
      proxyNextAnswer = null;
      return http.Response(proxyBody, proxy); // the reverse proxy gave up, the step is written
    }
    return _json(200, result);
  }

  /// Like parcel_checks.finish_parcel_check: what is missing, extra, of another count, unknown codes.
  Map<String, dynamic> _parcelCheck(Map<String, dynamic> b) {
    final expected = parcelStock[b['parcel_id']] ?? const {};
    final qtyMode = b['mode'] == 'qty';
    final counted = <int, num>{
      for (final c in (b['counts'] as List).cast<Map<String, dynamic>>())
        c['item_id'] as int: qtyMode ? num.parse('${c['qty']}') : 1,
    };
    Map<String, dynamic> head(int i) => {
      'item_id': i,
      'sku': i == 40 ? 'BRZ-100' : 'FIL-200',
      'name': i == 40 ? 'Brzdové platničky' : 'Olejový filter',
      'uom': 'ks',
    };
    final missing = [
      for (final i in expected.keys)
        if (!counted.containsKey(i)) {...head(i), 'expected': '${expected[i]}'},
    ];
    final extra = [
      for (final i in counted.keys)
        if (!expected.containsKey(i)) {...head(i), 'counted': qtyMode ? '${counted[i]}' : null},
    ];
    final qty = [
      for (final i in expected.keys)
        if (qtyMode && counted.containsKey(i) && counted[i] != expected[i])
          {...head(i), 'expected': '${expected[i]}', 'counted': '${counted[i]}'},
    ];
    final unknown = (b['codes'] as List? ?? const []).cast<String>();
    final diff = missing.isNotEmpty || extra.isNotEmpty || qty.isNotEmpty || unknown.isNotEmpty;
    parcelChecks.removeWhere((k) => k['check_id'] == b['check_id']);
    return {
      'check_id': b['check_id'] ?? 90,
      'parcel_id': b['parcel_id'],
      'mode': b['mode'],
      'status': diff ? 'diff' : 'ok',
      'blocked': diff && parcelCheckBlock,
      'missing': missing,
      'extra': extra,
      'qty': qty,
      'unknown': unknown,
      'ok_items': expected.keys.where(counted.containsKey).length - qty.length,
    };
  }

  Iterable<Map<String, dynamic>> sent(String command) => commands.where((c) => c['command'] == command);
}

Session newSession(FakeServer server, [Store? store]) {
  codesDir = () async => throw UnsupportedError('the codes of the warehouse in memory only'); // no files in widget tests
  keptDocsDir = () async => throw UnsupportedError('the documents kept in the memory of the process');
  if (store == null) KeptDocs.memory.clear(); // a new device; the same store = the same device after a restart
  return Session(store ?? MemoryStore(), clientFactory: (s) => ApiClient(s, client: MockClient(server.handle)));
}
