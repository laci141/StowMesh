import 'package:flutter/material.dart';

import '../api.dart';
import '../app_scope.dart';
import '../code_kind.dart';
import '../scan.dart';
import '../sound.dart';
import '../steps.dart';
import '../widgets/scan_bar.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';
import '../theme/activity.dart';
import 'pick_list.dart';
import 'item_detail.dart';
import 'pick_overview.dart';

enum PickStage { parcel, place, item, qty, done }

/// The server refused the place of a pick (goods not there, quarantine, tag needed…): scan the place again.
const _placeRefused = {
  'insufficient_stock',
  'not_pickable',
  'unknown_tag',
  'wrong_item',
  'empty_tag',
  'tag_required',
  'wrong_location',
};

/// Picking one order step by step: parcel label, then for every place in the walk order the place (or its tag),
/// the item and the quantity. Each step goes to the server with its own step id; a step that did not get an
/// answer is sent again with the same id, so it is never written twice.
class PickOrderScreen extends StatefulWidget {
  const PickOrderScreen({
    super.key,
    required this.orderId,
    required this.docNo,
    this.runId,
    this.customer,
    this.pickArea,
  });

  final int orderId;
  final String? pickArea; // a part of the order (V-D2, V-D5): '' = the main area, null = the whole order
  final String docNo;
  final String? customer; // whom the order goes to (name from the ERP), shown instead of the number
  final int? runId; // only the stops of this run (a part of the order in another zone belongs to another run)

  @override
  State<PickOrderScreen> createState() => _PickOrderScreenState();
}

class _PickOrderScreenState extends State<PickOrderScreen> with ScanListener, WorkSteps {
  List<PickRow>? _rows;
  PickStage _stage = PickStage.parcel;
  int? _parcelId;
  String? _sscc;
  // the document's open parcel from before (V-B2): it goes on only after its label is scanned again
  int? _openId;
  String? _openSscc;
  String? _reopening; // the label of the closed parcel being opened again (V-B6)
  int? _locationId; // scanned place
  String? _tagCode; // scanned tag (instead of a place)
  bool _manual = false; // item confirmed by typing, not scanning
  String? _scannedPlace; // the place scanned (can differ from the task's)
  int _total = 0; // places of the document (for the progress)
  int _hidden = 0; // open places of the document not in the rows (e.g. waiting for a new place)
  int _parcels = 0; // parcels closed here
  List<Map<String, dynamic>> _partsLeft = const []; // V-D4: open places of the other parts of the order
  final _putOff = <int>{}; // tasks put off ("later") since the last pick or "not found"
  final _qty = TextEditingController();
  bool _qtyTyped = false; // a digit was typed on the keypad (the first one replaces the proposal)

  PickRow? get _current => (_rows == null || _rows!.isEmpty) ? null : _rows!.first;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    watchRefusals(_doc, _load);
    if (_rows == null && !busy) _load();
  }

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  /// Loads the rows; false when it failed ([quiet]: without the red error — the caller says what happened).
  Future<bool> _load({bool quiet = false}) async {
    startBusy();
    final first = _rows == null;
    try {
      final r = await loadDoc(_doc, () => withSession(
        context,
        (s) => s.api!.get(
          '/v1/work/pick',
          token: s.token,
          query: {
            'order_id': widget.orderId,
            if (widget.runId != null) 'run_id': widget.runId,
            if (widget.pickArea != null) 'pick_area': widget.pickArea,
          },
        ),
      ), again: () => _load(quiet: true));
      if (!mounted) return false;
      learnCodes(_scanGet, r['codes']); // B2: the codes of the order read without a call
      setState(() {
        _rows = [for (final x in r['rows'] as List) PickRow.fromJson(x as Map<String, dynamic>)];
        // B2 offline: the steps of this order still in the queue are done here, though the server has not got them
        for (final q in waitingOf(_doc)) {
          final row = _rowOf(q.step);
          if (row != null) _applyLocally(q.step, row);
        }
        final places = r['places'];
        if (places is Map<String, dynamic>) {
          // places of the whole document from the server: back on the document the counter goes on, not from 0
          // (pilot video 11. 12.: 2/12 turned 0/10)
          _total = places['total'] as int;
          _hidden = (_total - (places['done'] as int) - _rows!.length).clamp(0, _total);
        }
        // the other parts of the order (V-D4): what is left there and who picks it
        _partsLeft = [
          for (final p in (r['parts'] as List? ?? const []))
            if ((p as Map<String, dynamic>)['places_left'] is int && (p['places_left'] as int) > 0) p,
        ];
        // back on the document: its open parcel goes on, no new label (pilot 16.12.: two empty parcels per document)
        // — but only after its label is scanned, which proves the goods go into the right box (V-B2).
        // Not in a run: there the parcel sits in its slot of the cart and the run screen leads.
        final parcel = r['parcel'];
        if (first && widget.runId == null && _parcelId == null && parcel is Map<String, dynamic>) {
          _openId = parcel['parcel_id'] as int;
          _openSscc = '${parcel['sscc']}'.trim();
        }
        _resetPlace();
      });
      // the order's note from the ERP (P1.2): read once when the order opens, before the first scan
      final note = '${r['note'] ?? ''}'.trim();
      if (first && note.isNotEmpty) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (mounted) _showNote(note);
        });
      }
      return true;
    } catch (e) {
      if (!quiet) fail(e);
      return false;
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  void _resetPlace() {
    _locationId = null;
    _tagCode = null;
    _scannedPlace = null;
    _manual = false;
    if (_current == null) {
      _stage = PickStage.done;
    } else if (_parcelId == null) {
      _stage = PickStage.parcel;
    } else {
      _stage = PickStage.place;
    }
  }

  /// The rows did not load (lost answer when the document opened): only "Retry" makes sense.
  @override
  bool get canReload => (_rows == null || refusalUnread) && !busy;

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    if (_rows == null) {
      fail(t('err.network')); // without the rows a scan cannot be taken: say so, "Retry" loads them
      return;
    }
    final code = scan.code.trim();
    switch (_stage) {
      case PickStage.parcel:
        _scanParcel(code);
      case PickStage.place:
        _scanPlace(code);
      case PickStage.item:
      case PickStage.qty: // another item or place corrects the step before it
        _scanItem(code, scan.manual);
      case PickStage.done:
        break;
    }
  }

  /// Keypad: digits set the quantity, Enter confirms, ESC goes one step back.
  @override
  void onKey(PadKey key) {
    if (blocked) return;
    switch (key.kind) {
      case PadKind.char when _stage == PickStage.qty && key.isDigit:
        final text = _qtyTyped ? _qty.text : '';
        _qtyTyped = true;
        _qty.text = text + key.char!.replaceAll(',', '.');
      case PadKind.backspace when _stage == PickStage.qty:
        _qtyTyped = true;
        final text = _qty.text;
        _qty.text = text.isEmpty ? '' : text.substring(0, text.length - 1);
      // a typed "0" + Enter is a slip on the keypad as easily as an answer: it asks like "Not found" (simulator
      // seed 228); the NOTHING HERE button after "−" stays without a question (V-M2)
      case PadKind.enter when _stage == PickStage.qty:
        _zero ? _short() : _pressConfirm();
      case PadKind.escape when _stage == PickStage.qty && _tagCode == null:
        setState(() => _stage = PickStage.item);
      case PadKind.escape when _stage == PickStage.qty || _stage == PickStage.item:
        setState(_resetPlace);
      default:
        break;
    }
  }

  @override
  Future<void> onRejected(ApiException e) async {
    _refusal = error;
    final data = e.data;
    final rest = e.code == 'over_pick' && data is Map ? data['rest'] : null;
    if (rest != null && _stage == PickStage.qty && mounted) {
      // more than the place has for the task: the picker stays at the quantity, with what is left there
      // (pilot 16.12.: back to "scan the place" after each refusal, the place and the item scanned again)
      setState(() {
        _qty.text = formatQty('$rest');
        _qtyTyped = false;
        // a colleague took some: the item scanned again offers what is left, not the refused quantity (seed 474540)
        final row = _current;
        if (row != null && num.parse('$rest') < (num.tryParse(row.qty) ?? 0)) _rows![0] = row.withQty(_qty.text);
        qtyReplaced(_qty);
      });
    } else if (e.code == 'task_closed' || e.code == 'expired' || e.code == 'over_pick') {
      await readAfterRefusal(_load); // expired: the task got another place; over_pick: the task changed meanwhile
    } else if (_placeRefused.contains(e.code) && _stage == PickStage.qty && mounted) {
      final row = _current, place = _tagCode ?? _scannedPlace;
      setState(_resetPlace); // the error stays; the picker scans the place again
      if (e.code == 'insufficient_stock' && row != null && place != null) {
        // which place was meant and which is right (paper test 16.12.: "not on the scanned place" — which one?)
        fail(t('pick.not_here', {'place': place, 'sku': row.sku, 'target': row.placeCode}));
      }
    } else if (e.code == 'bad_parcel' && mounted) {
      setState(() {
        _parcelId = null;
        _sscc = null;
        _resetPlace();
      });
    } else if (e.code == 'parcel_still_open' && data is Map && mounted) {
      // another open parcel of the document the reader did not know: it goes on, or the next new label asks (V-B3)
      setState(() {
        _openId = data['parcel_id'] as int?;
        _openSscc = '${data['sscc']}';
      });
    }
  }

  /// The end of a parcel label as on the sticker: "…0100" (V-B).
  static String _end(String sscc) => sscc.length > 4 ? '…${sscc.substring(sscc.length - 4)}' : sscc;

  /// The parcel goes on: picks go into it.
  void _take(int parcelId, String sscc) {
    setState(() {
      _parcelId = parcelId;
      _sscc = sscc;
      _openId = null;
      _openSscc = null;
      _resetPlace();
    });
    ok();
  }

  /// A parcel label (V-B2…V-B7): the open parcel of the document goes on; a new label opens a new parcel
  /// (with an open one the picker is asked whether to close it); a closed parcel of this document can be opened
  /// again; a parcel of another document or a shipped one is said exactly.
  Future<void> _scanParcel(String label) async {
    final code = ssccOf(label);
    if (code == null) {
      fail(t('pick.not_sscc', {'code': label}));
      return;
    }
    if (code == _openSscc && _openId != null) {
      _take(_openId!, code);
      return;
    }
    Map<String, dynamic>? p;
    var looked = false;
    await guard(() async {
      try {
        p = await withSession(context, (s) => s.api!.get('/v1/parcels/$code', token: s.token));
      } on ApiException catch (e) {
        if (e.status != 404) rethrow;
      }
      looked = true;
    });
    if (!looked || !mounted) return;
    final found = p;
    if (found == null || found['status'] == 'cancelled') {
      await _openNew(code); // a cancelled (empty) parcel leaves its label free (V-B5)
      return;
    }
    final status = found['status'];
    if (status == 'shipped') {
      fail(t('pick.parcel_shipped', {'sscc': _end(code)}));
    } else if (found['outbound_order_id'] != widget.orderId) {
      final order = found['customer'] ?? found['erp_doc_no'];
      fail(order == null ? t('pick.parcel_other') : t('pick.parcel_of', {'sscc': _end(code), 'order': '$order'}));
    } else if (_otherPart(found)) {
      fail(t('err.parcel_other_part')); // V-D3: refused on the label, not only at the first item
    } else if (status == 'open') {
      _take(found['parcel_id'] as int, code);
    } else {
      await _reopen(found['parcel_id'] as int, code);
    }
  }

  /// The parcel belongs to another part of this order (V-D3): another picker's part, or my part in another area.
  bool _otherPart(Map<String, dynamic> parcel) {
    if (parcel['order_part_id'] == null) return false;
    final me = App.of(context).session.user?.id;
    return parcel['part_picker_id'] != me || (parcel['pick_area'] ?? '') != (widget.pickArea ?? '');
  }

  /// A new label: with the document's parcel still open, the picker says whether that one is full (V-B3).
  Future<void> _openNew(String code) async {
    final open = _openSscc;
    if (open != null) {
      final yes = await askYesNo(
        t('pick.still_open_q', {'sscc': _end(open)}),
        icon: Icons.inventory,
        careful: true,
        detail: t('pick.still_open_detail', {'sscc': _end(open)}),
        yes: t('pick.still_open_yes'),
        no: t('pick.still_open_no', {'sscc': _end(open)}),
      );
      if (yes != true || !mounted) return;
    }
    await _send(
      WorkStep('open_parcel', {
        'order_id': widget.orderId,
        'sscc': code,
        // one open parcel per document (V-B3); a run's slot is led by the run screen as before
        if (widget.runId == null) 'close_open': open != null,
        if (widget.pickArea != null) 'pick_area': widget.pickArea, // the parcel of my part (V-D3)
      }),
    );
  }

  /// The order at a glance (V-O1…V-O3): progress, what is missing where, its parcels; a closed parcel can be
  /// opened again from there (V-O2 → V-B6, with the same question as on its scan).
  Future<void> _overview() async {
    if (blocked) return;
    final r = await Navigator.push<Reopen>(
      context,
      stowRoute(context, (_) => PickOverviewScreen(orderId: widget.orderId, title: widget.customer ?? widget.docNo)),
    );
    if (r == null || !mounted) return;
    if (r.sscc == _sscc && _parcelId != null) return; // already the one picked into
    await _reopen(r.parcelId, r.sscc);
  }

  /// A closed parcel of this document, closed by mistake: open it again and go on into it (V-B6).
  Future<void> _reopen(int parcelId, String code) async {
    final open = _openSscc ?? (_parcelId != null ? _sscc : null);
    final yes = await askYesNo(
      t('pick.reopen_q', {'sscc': _end(code)}),
      icon: Icons.inventory,
      detail: open == null ? null : t('pick.reopen_detail', {'sscc': _end(open)}),
      yes: t('pick.reopen_yes'),
      no: t('pick.reopen_no'),
    );
    if (yes != true || !mounted) return;
    _reopening = code;
    await _send(WorkStep('reopen_parcel', {'parcel_id': parcelId, 'close_open': true}));
  }

  Future<void> _scanPlace(String code) async {
    if (ssccOf(code) != null) {
      // pilot 16.12.: eight parcel labels in a row at "scan the place", each "place 0200… is not in the system"
      fail(t('pick.label_at_place', {'place': _current!.placeCode}));
      return;
    }
    await guard(() async {
      final s = await _scan(code, 'place');
      if (!mounted || await _tagOrPlace(s) || !mounted) return;
      // the item before the place (pilot 16.12.: "place <EAN> is not in the system")
      if (s.matches.contains('item')) {
        fail(t('pick.item_at_place', {'place': _current!.placeCode}));
      } else {
        fail(isWebLink(code) ? t('scan.web_link') : t('pick.unknown_place', {'code': code.toUpperCase()}));
      }
    });
  }

  Future<Map<String, dynamic>> _scanGet(String p, Map<String, Object?> q) =>
      withSession(context, (s) => s.api!.get(p, token: s.token, query: q));

  /// The server says what the code is (review v19 H1): one call per scan, none for a code of the order (B2).
  Future<Scanned> _scan(String code, String context) => scanHere(_scanGet, code, context: context);

  /// A tag (also a sticker of another system) or a place was scanned: the row goes on from it. False = neither.
  Future<bool> _tagOrPlace(Scanned s) async {
    if (s.kind == 'bad_tag') {
      fail(t('err.bad_tag'));
    } else if (s.isTag) {
      _atTag(s.code);
    } else if (s.kind == 'location') {
      await _atPlace(s.location!);
    } else {
      return false;
    }
    return true;
  }

  void _atTag(String code) {
    _tagCode = code;
    _locationId = null;
    _scannedPlace = null;
    _manual = false;
    _toQty(_current!);
    ok();
  }

  /// A place was scanned (in any step of the row): the row continues from the item. A place of no row is asked
  /// at once whether the item lies there (paper test 16.12.: a second, stray scan replaced the right place without a
  /// word and the pick was refused only at the confirmation, without saying which place was meant).
  Future<void> _atPlace(Map<String, dynamic> place) async {
    final row = _current!;
    final found = place['code'] as String; // the server's code: the scan may differ in case or prefix
    bool at(PickRow x) => found == x.placeCode || found == x.locationCode;
    final other = at(row) ? null : _rows!.where(at).firstOrNull; // a place of another row: the picker went there first
    if (!at(row) && other == null && await _itemAt(row, place['location_id'] as int) == false) {
      if (!mounted) return;
      final kept = _stage != PickStage.place ? (_tagCode ?? _scannedPlace) : null; // the place scanned before stays
      fail(
        kept == null
            ? t('pick.not_here', {'place': found, 'sku': row.sku, 'target': row.placeCode})
            : t('pick.not_here_kept', {'place': found, 'sku': row.sku, 'target': kept}),
      );
      return;
    }
    if (!mounted) return;
    setState(() {
      _locationId = place['location_id'] as int;
      _tagCode = null;
      _scannedPlace = found;
      _manual = false;
      _stage = PickStage.item;
    });
    if (at(row)) {
      ok();
    } else if (other != null) {
      _switchTo(other);
      ok(t('pick.switched', {'sku': other.sku}));
    } else {
      warn(t('pick.other_place'));
    }
  }

  /// Does the item of [row] lie free at [locationId] (or in its tags)? Null when the server did not answer — then
  /// the server decides at the confirmation as before.
  Future<bool?> _itemAt(PickRow row, int locationId) async {
    try {
      final r = await withSession(
        context,
        (s) => s.api!.get(
          '/v1/stock',
          token: s.token,
          query: {'item_id': row.itemId, 'location_id': locationId, 'limit': 50},
        ),
      );
      // on hand and not held is enough: a piece reserved for another order the server may still swap
      return (r['rows'] as List).any((x) => (x as Map)['hold_code'] == null && (num.tryParse('${x['qty']}') ?? 0) > 0);
    } on ApiException catch (e) {
      if (e.isUnanswered) return null;
      rethrow;
    }
  }

  /// Back to the place of the task after another place was scanned (paper test 16.12.: no way back but ESC on a Zebra).
  void _backToPlace() => setState(() {
    info = null;
    _resetPlace();
  });

  /// The picker takes another row of the document first: it goes to the top, the rest keeps the walk order.
  /// No "later" is sent, so skipping a row is not a sign of a missing piece.
  void _switchTo(PickRow row) {
    _rows!
      ..remove(row)
      ..insert(0, row);
  }

  /// The item — or a place / tag scanned instead (the picker corrects the place before the item).
  Future<void> _scanItem(String code, bool manual) async {
    if (ssccOf(code) != null) {
      fail(t('pick.label_at_item', {'sku': _current!.sku}));
      return;
    }
    final why = justReplaced ? error : null; // the same item scanned before the refusal was read: it stays
    await guard(() async {
      final s = await _scan(code, 'item');
      if (!mounted) return;
      final ids = s.itemIds;
      if (ids.isEmpty && await _tagOrPlace(s)) return;
      if (!mounted) return;
      var row = _current!;
      String? text;
      if (!ids.contains(row.itemId)) {
        // An item of another row: prefer the row at the scanned place, else the first row with that item
        // (then it is the same item from another place, which the server checks).
        final match = _rows!.where((x) => ids.contains(x.itemId));
        final other =
            match.where((x) => x.placeCode == _scannedPlace || x.locationCode == _scannedPlace).firstOrNull ??
            match.firstOrNull;
        if (other == null) {
          fail(ids.isEmpty && isWebLink(code) ? t('scan.web_link') : t('pick.wrong_item', {'code': code}));
          return;
        }
        _switchTo(other);
        row = other;
        text = t('pick.switched', {'sku': other.sku});
        // the other row's item at a scanned place where it does not lie: said now, not at the confirmation
        // (pilot 18.12., Q4: B11999 scanned at 3BB04E1, refused only after Confirm with two messages)
        final place = _scannedPlace, loc = _locationId;
        if (place != null &&
            loc != null &&
            _tagCode == null &&
            place != other.placeCode &&
            place != other.locationCode &&
            await _itemAt(other, loc) == false) {
          if (!mounted) return;
          setState(_resetPlace);
          fail(t('pick.not_here', {'place': place, 'sku': other.sku, 'target': other.placeCode}));
          return;
        }
      }
      _manual = manual;
      _toQty(row);
      ok(text);
      if (why != null && text == null) setState(() => error = why);
    });
  }

  void _toQty(PickRow row) {
    _qty.text = row.qty;
    _qtyTyped = false;
    _stage = PickStage.qty;
  }

  /// The step is "busy" only while it is on the way; questions to the person come after it.
  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    await guard(() async => r = switch (step.command) {
          _ when _foretold(step) => await runQueued(step, _doc, label: _label(step)),
          // a new parcel closes the open one (close_open): the picks still waiting for it go first (gate seed 775444)
          'pick' || 'pick_short' || 'close_parcel' || 'open_parcel' || 'reopen_parcel' =>
            await runAfterQueue(step, _doc, label: _rowOf(step) == null ? null : _label(step), openParcels: _openParcels),
          _ => await run(step),
        });
    if (r != null && mounted) await _after(step, r!);
  }

  /// Every open parcel of the order: a new label closes them all, also one opened at the cart or the merge place.
  Future<Set<int>> _openParcels() async {
    final r = await withSession(context, (s) => s.api!.get('/v1/outbound-orders/${widget.orderId}', token: s.token));
    return {
      for (final p in (r['parcels'] as List? ?? const []).cast<Map<String, dynamic>>())
        if (p['status'] == 'open' && p['shipment_id'] == null) p['parcel_id'] as int, // a common one stays open
    };
  }

  /// B2 offline: the steps of this order in the queue of the device.
  /// Each part of a split order on its own: another list, another copy on the device (review v22 A27).
  String get _doc => 'pick:${widget.orderId}${(widget.pickArea ?? '').isEmpty ? '' : ':${widget.pickArea}'}';

  /// Design 20, 4.1: a pick at the very place of the task, no more than the task takes there, "later" and "not
  /// found" are foretold (the row shrinks or goes); a pick from another place or a tag needs the server (what lies
  /// there), opening and closing a parcel too (its label).
  bool _foretold(WorkStep step) {
    final row = _rowOf(step);
    if (row == null) return false;
    return switch (step.command) {
      'pick_later' || 'pick_short' => true,
      'pick' => step.args['location_id'] != null &&
          (_most(row) ?? -1) >= (num.tryParse('${step.args['qty']}') ?? double.infinity),
      _ => false,
    };
  }

  PickRow? _rowOf(WorkStep step) {
    final id = step.args['task_id'];
    for (final x in _rows ?? const <PickRow>[]) {
      if (x.taskId == id) return x;
    }
    return null;
  }

  String _label(WorkStep step) {
    final row = _rowOf(step)!;
    final what = '${row.sku} · ${row.placeCode}';
    return switch (step.command) {
      'pick' => '${formatQty('${step.args['qty']}')} ${row.uom} · $what · ${widget.docNo}',
      'pick_short' => '${t('pick.short_yes')} · $what · ${widget.docNo}',
      _ => '$what · ${widget.docNo}',
    };
  }

  @override
  Future<void> retry() async {
    final step = pending;
    if (step == null) {
      if ((_rows == null || refusalUnread) && await _load() && mounted) setState(() => error = null);
      return;
    }
    await _send(step);
  }

  /// "−" went down to 0: the box or tag at the place is empty (V-M2).
  bool get _zero => num.tryParse(_qty.text.replaceAll(',', '.')) == 0;

  Future<void> _pressConfirm() async {
    if (!pressMeantOld(_qty)) await _confirm();
  }

  Future<void> _confirm() async {
    final row = _current!;
    if (_zero) {
      // the same as "Not found" (V-M3): nothing is written off, the place gets a recount; the 0 is the answer
      final why = await _shortReason();
      if (why == null || !mounted) return;
      await _sendQuiet(
        WorkStep('pick_short', {
          'task_id': row.taskId,
          'location_id': row.locationId,
          'reason': 'not_found',
          if (why.isNotEmpty) 'short_reason': why,
        }, item: row.itemId == 0 ? null : row.itemId),
      );
      return;
    }
    final q = parseQty(_qty.text);
    if (q == null) {
      fail(t('pick.bad_qty'));
      return;
    }
    final most = _most(row);
    if (most != null && q > most) {
      // pilot 16.12.: "+" went over the task and the server refused it in words of a reservation
      fail(t('pick.too_many', {'qty': formatQty('$most'), 'uom': row.uom}));
      return;
    }
    if (row.critical) {
      // V-P2: 8 packs instead of 8 pieces is the costly mistake; another question than the usual ones,
      // and Enter does not answer it (careful) — the count was just typed with that very key
      final qty = qtyText(q);
      final pieces = await askYesNo(
        t('pick.critical_q', {'qty': qty, 'uom': row.uom}),
        icon: Icons.inventory_2,
        careful: true,
        detail: _packText(row, q),
        yes: t('pick.critical_yes', {'qty': qty, 'uom': row.uom}),
        no: t('pick.critical_fix'),
      );
      if (pieces != true || !mounted) return;
    }
    // the list was read again while a question was open (the queue sent its steps when the Wi-Fi came back): the
    // place scanned is gone and the row may be another — never a pick without its place (gate seed 775427)
    if (_stage != PickStage.qty || _current != row) return;
    final step = WorkStep('pick', {
      'task_id': row.taskId,
      'qty': qtyText(q),
      'parcel_id': _parcelId,
      if (_tagCode != null) 'tag_code': _tagCode else 'location_id': _locationId,
      'entry_method': _manual ? 'manual' : 'scan',
    }, item: row.itemId == 0 ? null : row.itemId);
    await _send(step);
  }

  /// A scanned item whose count is not confirmed yet: leaving would drop it without a word (pilot 18.12., Q1).
  bool get _unsaved => _stage == PickStage.qty && _current != null && !_zero;

  /// Finish later / Back: an unconfirmed count is confirmed or dropped on purpose first (18.12.);
  /// Back on the question stays here. A confirm that did not go through (refused, lost, "fix the count") stays too.
  Future<void> _leave() async {
    if (_unsaved) {
      final row = _current!;
      final args = {'qty': _qty.text, 'uom': row.uom, 'sku': row.sku};
      final answer = await askYesNo(
        t('pick.leave_q', args),
        icon: Icons.pause,
        detail: t('pick.leave_detail', args),
        yes: t('pick.leave_yes', args),
        no: t('pick.leave_no'),
      );
      if (answer == null || !mounted) return;
      // the list was read again meanwhile: the count asked about is no longer on the screen, stay (seed 775427)
      if (answer && (_stage != PickStage.qty || _current != row)) return;
      if (answer) {
        await _confirm();
        if (!mounted || pending != null || error != null || _stage == PickStage.qty) return;
        // that was the last piece: stay on "done · close the parcel" — leaving here left the parcel open and the
        // order gone from the list (test #70 R2: Back, "Don't save" slipped, the next tap confirmed)
        if (_stage == PickStage.done && _hasParcel) return;
      }
    }
    // the order is done, its parcel still open: close it now, or leave on purpose (the list keeps it, V-L3);
    // careful: closing takes a tap, not the next Enter (gate seed 739983: Back, a label scanned, Enter closed it)
    if (_stage == PickStage.done && _hasParcel) {
      final close = await askYesNo(
        t('pick.done_leave_q', {'sscc': _end(_sscc ?? _openSscc ?? '')}),
        icon: Icons.inventory,
        careful: true,
        detail: t('pick.done_leave_detail'),
        yes: t('pick.close_parcel'),
        no: t('pick.done_leave_no'),
      );
      if (close == null || !mounted) return;
      if (close) return _closeParcel();
    }
    if (mounted) Navigator.pop(context);
  }

  bool get _hasParcel => _parcelId != null || _openId != null;

  /// V-P1: what the count is in packs ("8 ks = 1 balenie po 8 ks"); null when the item has no pack size.
  String? _packText(PickRow row, num? q) {
    final pack = row.packQty;
    if (pack == null || pack <= 1 || q == null || q <= 0) return null;
    final whole = (q / pack + 1e-9).floor();
    final rest = q - whole * pack;
    final args = {
      'qty': qtyText(q),
      'uom': row.uom,
      'pack': qtyText(pack),
      'packs': '$whole',
      'rest': qtyText(rest),
    };
    if (whole == 0) return t('pick.pack_less', args);
    return t(rest.abs() < 0.0005 ? 'pick.pack_eq' : 'pick.pack_eq_rest', args);
  }

  /// The most the task takes at the place scanned: its rows at that very place (two lots there = two rows, one
  /// pick splits over them). Null at another place or a tag — the server knows what lies there.
  num? _most(PickRow row) {
    if (_tagCode != null || (_scannedPlace != row.placeCode && _scannedPlace != row.locationCode)) return null;
    return _rows!
        .where((x) => x.taskId == row.taskId && x.locationCode == row.locationCode)
        .fold<num>(0, (a, x) => a + (num.tryParse(x.qty) ?? 0));
  }

  Future<void> _short() async {
    final row = _current!;
    final yes = await askYesNo(
      t('pick.short_q', {'sku': row.sku, 'place': row.placeCode}),
      careful: true,
      detail: t('pick.short_detail'),
      yes: t('pick.short_yes'),
      no: t('pick.short_no'),
    );
    if (yes != true || !mounted) return;
    final why = await _shortReason();
    if (why == null || !mounted) return;
    await _sendQuiet(
      WorkStep('pick_short', {
        'task_id': row.taskId,
        'location_id': row.locationId,
        'reason': 'not_found',
        if (why.isNotEmpty) 'short_reason': why,
      }, item: row.itemId == 0 ? null : row.itemId),
    );
  }

  List<Map<String, dynamic>>? _shortReasons; // P4.2: the warehouse's list, read once; null = not read yet

  /// P4.2: after a confirmed shortage, an optional reason from the warehouse's list (damaged, wrong goods …).
  /// '' = without a reason (the first answer, Enter takes it), null = Back: nothing is sent. An empty list asks
  /// nothing, and a list that cannot be read neither — the reason is extra, the shortage goes as before.
  Future<String?> _shortReason() async {
    if (_shortReasons == null) {
      // the screen waits for the list: a confirm tapped meanwhile wrote a pick of the task, the shortage after it
      // was refused and the question of the pick got lost (gate seed 739732, slow Wi-Fi)
      setState(() => busy = true);
      try {
        final r = await withSession(context, (s) => s.api!.get('/v1/short-reasons', token: s.token));
        _shortReasons = ((r['rows'] as List?) ?? const []).cast<Map<String, dynamic>>();
      } catch (_) {
        return '';
      } finally {
        if (mounted) setState(() => busy = false);
      }
    }
    if (_shortReasons!.isEmpty || !mounted) return '';
    Sounds.cue(Cue.attention);
    final answer = await showModalBottomSheet<Object>(
      context: context,
      isDismissible: false,
      enableDrag: false,
      isScrollControlled: true,
      builder: (ctx) => PadAnswer(
        child: SafeArea(
          top: false,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const SizedBox(height: 16),
              Text(t('pick.short_reason_q'), textAlign: TextAlign.center, style: Theme.of(ctx).textTheme.titleLarge),
              const SizedBox(height: 8),
              Flexible(
                child: Builder(
                  builder: (inPanel) => ListView(
                    shrinkWrap: true,
                    padding: const EdgeInsets.fromLTRB(20, 4, 20, 20),
                    children: [
                      FilledButton.icon(
                        key: const Key('pick.short_reason.none'),
                        style: StowTheme.answerYes(),
                        onPressed: () => PadAnswer.yes(inPanel),
                        icon: const Icon(Icons.check),
                        label: Text(t('pick.short_reason_none').toUpperCase()),
                      ),
                      for (final r in _shortReasons!) ...[
                        const SizedBox(height: 10),
                        OutlinedButton(
                          key: Key('pick.short_reason.${r['code']}'),
                          style: OutlinedButton.styleFrom(
                            minimumSize: const Size.fromHeight(56),
                            textStyle: const TextStyle(fontSize: 19),
                          ),
                          onPressed: () => Navigator.pop(ctx, r['code'] as String),
                          child: Text('${r['name']}', textAlign: TextAlign.center),
                        ),
                      ],
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
    return answer == true
        ? ''
        : answer is String
        ? answer
        : null;
  }

  /// "Later" goes round the rest once; when every row left was put off already, it says so instead of another round
  /// (pilot video 11. 12.: 60 × "Later" in 40 s round six rows, with no way out shown).
  Future<void> _later() async {
    final row = _current!;
    if (_rows!.every((x) => _putOff.contains(x.taskId))) {
      warn(t('pick.all_later', {'n': _rows!.length}));
      return;
    }
    _putOff.add(row.taskId);
    await _sendQuiet(WorkStep('pick_later', {'task_id': row.taskId, 'location_id': row.locationId},
        item: row.itemId == 0 ? null : row.itemId));
  }

  /// "Later" and "Not found" say nothing themselves: a red refusal shown before them (e.g. of a pick tapped just
  /// before) stays, or the person never learns the pick did not count (gate seeds 209409: confirm, then Later 50 ms
  /// after the refusal; 739675: Not found, the refusal of the pick came while it was on the way).
  Future<void> _sendQuiet(WorkStep step) async {
    _refusal = error;
    await _send(step);
    final shown = _refusal;
    if (mounted && shown != null && pending == null && error == null) setState(() => error = shown);
  }

  String? _refusal; // the red text of the last refusal, kept over a quiet step (see [_sendQuiet])

  /// What happens after a successful step: questions from the server, then the next place.
  Future<void> _after(WorkStep step, Map<String, dynamic> r) async {
    if (step.command == 'open_parcel' || step.command == 'reopen_parcel') {
      // the parcel is open (also after Retry of a lost answer): picks go into it; another open one was closed (V-B3)
      _take(r['parcel_id'] as int, (step.args['sscc'] as String?) ?? _reopening ?? '');
      _reopening = null;
      return;
    }
    if (step.command == 'close_parcel') {
      // a lost answer sent again by Retry ends here too: the closed parcel never stays the current one (simulator)
      if (r['status'] != 'cancelled') _parcels++; // an empty parcel the server cancels instead of closing
      if (_current == null) {
        Navigator.pop(context);
        return;
      }
      _newParcel();
      ok();
      return;
    }
    final row = _current;
    String? text;
    if (step.command == 'pick' || step.command == 'pick_short') _putOff.clear();
    if (step.command == 'pick' && row != null) {
      text = t('pick.picked', {'qty': step.args['qty'], 'uom': row.uom});
      final ask = r['ask'];
      if (ask is Map<String, dynamic>) await _answer(ask, row);
      if (r['count_task'] != null) text = '$text. ${t('pick.count_task')}';
    }
    if (!mounted) return;
    // the pick is written whatever became of the answer to its question: never offer it again (#241, seed 7117 —
    // the answer lost, then the reload lost, and the same task was picked a second time)
    // read again while it was on the way: the list may hold it already, and another row is the current one
    final mine = isRead(step) ? null : step.args['task_id'] == null ? row : _rowOf(step);
    if (row != null) setState(() => mine == null ? _resetPlace() : _applyLocally(step, mine));
    if (pending != null) return; // the answer to the question got lost: "Retry" stays on screen
    ok(text, _stage == PickStage.done ? Cue.done : Cue.ok); // the last place: the "done" sound (V-Z3)
    if (r['queued'] == true) return; // kept in the queue: the list changed here, the server has not got it yet
    var loaded = false;
    await guard(() async => loaded = await _load(quiet: true));
    if (!mounted) return;
    if (!loaded) {
      // the step is written, only the list did not come: say so, never offer the same pick again (review v16 A1)
      warn(text == null ? t('pick.list_not_loaded') : '$text. ${t('pick.list_not_loaded')}');
    } else if (text != null && error == null) {
      setState(() => info = text);
    }
  }

  /// The step is written: the list changes here at once (the picked row shrinks or goes, "later" goes last,
  /// "not found" goes), so a lost reload cannot show the same step as still to do — a second Enter after a lost
  /// reload wrote a second piece (review v16 A1).
  void _applyLocally(WorkStep step, PickRow row) {
    final i = _rows!.indexOf(row);
    if (i < 0) return;
    if (step.command == 'pick_later') {
      _rows!
        ..removeAt(i)
        ..add(row);
      _resetPlace();
      return;
    }
    if (step.command != 'pick' && step.command != 'pick_short') return;
    final left = step.command == 'pick_short'
        ? 0
        : (num.tryParse(row.qty) ?? 0) - (num.tryParse('${step.args['qty']}') ?? 0);
    if (left < -0.0005) {
      // more lots at the place, a row for each: the pick goes on over the next one ([_most])
      final next = _rows!.indexWhere((x) => x != row && x.taskId == row.taskId && x.locationCode == row.locationCode);
      if (next >= 0) {
        final other = _rows![next];
        _rows!.removeAt(i);
        return _applyLocally(step.withArgs({...step.args, 'qty': qtyText(-left)}), other);
      }
    }
    if (left > 0.0005) {
      _rows![i] = row.withQty(qtyText(left));
    } else {
      _rows!.removeAt(i);
    }
    _resetPlace();
  }

  /// Server asks after the pick whether the place is empty / how much is left (wrong answer = signal).
  Future<void> _answer(Map<String, dynamic> ask, PickRow row) async {
    final question = ask['question'] as String;
    final place = _scannedPlace ?? row.placeCode; // the place the goods were taken from
    final text = question == 'empty'
        ? t('ask.empty', {'place': place, 'sku': row.sku})
        : t('ask.remaining', {'place': place, 'qty': formatQty('${ask['qty']}'), 'uom': row.uom, 'sku': row.sku});
    final yes = await askYesNo(text, yes: t('ask.ok_yes'), no: t('ask.ok_no'));
    if (yes == null || !mounted) return;
    await guard(
      () => run(
        WorkStep('answer_check', {
          'location_id': ask['location_id'],
          'item_id': ask['item_id'],
          'question': question,
          'ok': yes,
        }),
      ),
    );
  }

  /// Closes the current parcel: at the end of the document back to the list, otherwise the next parcel.
  /// In the middle of the document it asks first: on a reader the button sits beside "+" and a glove closed the
  /// open parcel by mistake (review v16 A4).
  Future<void> _closeParcel({bool ask = false}) async {
    final id = _parcelId ?? _openId; // at the end of the document also the open parcel from before (V-B8)
    if (id == null) return;
    // V-B4: closing in the middle means "the parcel is full"; breaking off is "Finish later"
    if (ask &&
        await askYesNo(
              t('pick.close_parcel_q', {'sscc': _end(_sscc ?? '')}),
              icon: Icons.inventory,
              careful: true,
              detail: t('pick.close_parcel_detail'),
              yes: t('pick.close_parcel_yes'),
              no: t('pick.close_parcel_no'),
            ) !=
            true) {
      return;
    }
    if (!mounted) return;
    await _send(WorkStep('close_parcel', {'parcel_id': id})); // the closing goes on in [_after], also after Retry
  }

  /// A refusal shown in red stays: "+" pressed right after a step must not hide why the step did not go
  /// (simulator, seed 896103); the next parcel scanned clears it.
  void _newParcel() => setState(() {
    _parcelId = null;
    _sscc = null;
    _openId = null;
    _openSscc = null;
    _stage = _current == null ? PickStage.done : PickStage.parcel;
  });

  String _prompt() {
    final row = _current;
    return switch (_stage) {
      PickStage.parcel when _openSscc != null => t('pick.parcel_back', {'sscc': _end(_openSscc!)}),
      PickStage.parcel => t('pick.scan_parcel'),
      PickStage.place => t('pick.scan_place', {'place': row?.placeCode ?? ''}),
      PickStage.item => t('pick.scan_item'),
      PickStage.qty => t('pick.check_qty'),
      PickStage.done => t('pick.done', {'no': widget.docNo}),
    };
  }

  Widget? _scanBar(PickRow? row) => switch (_stage) {
    PickStage.parcel => ScanBar(
      prompt: _prompt(),
      kind: ScanKind.package,
      title: t('pick.parcel_label'),
      hint: t('pick.sscc_hint'),
      keyboardType: TextInputType.number,
    ),
    PickStage.place => ScanBar(prompt: _prompt(), kind: ScanKind.location, target: row?.placeCode),
    // the code is on the card under the name, not twice (paper test 16.12.: "code of the item twice, name small")
    PickStage.item => ScanBar(prompt: _prompt(), kind: ScanKind.article, title: ''),
    PickStage.qty => ScanBar(
      prompt: _prompt(),
      kind: ScanKind.count,
      label: t('scan.l.check'),
      title: t('pick.and_confirm'),
    ),
    PickStage.done => null,
  };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final row = _current;
    final rows = _rows;
    if (rows != null && rows.length + _hidden > _total) _total = rows.length + _hidden;
    final left = (rows?.length ?? 0) + _hidden;
    final working = row != null && _stage != PickStage.done;
    // system Back in the quantity step asks like Finish later (the count may change without a rebuild: _leave decides)
    return PopScope(
      canPop: (_stage != PickStage.qty || row == null) && !(_stage == PickStage.done && _hasParcel),
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !blocked) _leave();
      },
      child: WorkScaffold(
        // the customer is what the picker knows the order by; the number stays for the office (paper test 16.12.)
        title: widget.customer == null ? t('pick.title') : '${t('pick.title')} · ${widget.docNo}',
        docNo: widget.customer ?? widget.docNo,
        onDocTap: _overview,
        busy: busy,
        error: error,
        progress: HeaderProgress(done: _total - left, total: _total, label: t('pick.places_done')),
        strip: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            SegmentBar(done: _total - left, total: _total),
            if (_stage != PickStage.done) _parcelStrip(),
          ],
        ),
        messages: messages(theme),
        scanBar: _scanBar(row),
        body: ListView(
          padding: EdgeInsets.all(isCompact(context) ? 6 : StowSizes.screenPadding),
          children: [if (working) _task(row), if (_stage == PickStage.done && rows != null) _done()],
        ),
        secondary: [
          // also in the quantity step on a reader (V-M5: test #67 had no way to say "not here" there)
          if (working && _stage != PickStage.parcel) ...[
            OutlinedButton.icon(
              key: const Key('pick.short'),
              style: _slim,
              onPressed: blocked ? null : _short,
              icon: const Icon(Icons.search_off),
              label: FittedBox(fit: BoxFit.scaleDown, child: Text(t('pick.short'), maxLines: 1)),
            ),
            OutlinedButton.icon(
              key: const Key('pick.later'),
              style: _slim,
              onPressed: blocked ? null : _later,
              icon: const Icon(Icons.schedule),
              label: FittedBox(fit: BoxFit.scaleDown, child: Text(t('pick.later_btn'), maxLines: 1)),
            ),
          ],
        ],
        primary: switch (_stage) {
          PickStage.qty when row != null => ListenableBuilder(
            listenable: _qty,
            builder: (_, _) => _zero
                ? FilledButton.icon(
                    key: const Key('pick.nothing_here'),
                    style: FilledButton.styleFrom(backgroundColor: context.stowColors.warn),
                    onPressed: blocked ? null : _confirm,
                    icon: const Icon(Icons.search_off),
                    label: Text(t('pick.nothing_here').toUpperCase(), overflow: TextOverflow.ellipsis),
                  )
                : FilledButton.icon(
                    key: const Key('pick.confirm'),
                    onPressed: blocked ? null : _pressConfirm,
                    icon: const Icon(Icons.check),
                    label: Text(
                      t('pick.confirm_qty', {'qty': _qty.text, 'uom': row.uom}),
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
          ),
          PickStage.done when rows != null =>
            _parcelId != null || _openId != null
                ? FilledButton.icon(
                    key: const Key('pick.close_parcel'),
                    // not while a step waits for "Retry": a closing whose answer was lost is sent again by Retry
                    // with its own id — a second tap sent a new closing into the closed parcel (gate seed 405309)
                    onPressed: blocked ? null : _closeParcel,
                    icon: const Icon(Icons.inventory),
                    label: Text(t('pick.close_parcel').toUpperCase()),
                  )
                : FilledButton.icon(
                    key: const Key('pick.to_list'),
                    onPressed: () => Navigator.pop(context),
                    icon: const Icon(Icons.list),
                    label: Text(t(widget.runId == null ? 'pick.to_list' : 'run.back')),
                  ),
          _ => null,
        },
      ),
    );
  }

  /// Not found / Later on a reader: lower, so that the quantity step still fits a Zebra with a large font.
  ButtonStyle? get _slim => isCompact(context) && _stage == PickStage.qty
      ? OutlinedButton.styleFrom(
          minimumSize: const Size(0, 38),
          visualDensity: VisualDensity.compact,
          tapTargetSize: MaterialTapTargetSize.shrinkWrap,
        )
      : null;

  /// Current parcel, or none yet; Finish later / Close.
  Widget _parcelStrip() {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    if (_sscc == null) {
      return InfoStrip(
        icon: Icons.inventory_2_outlined,
        child: Text(
          t('pick.no_parcel'),
          key: const Key('pick.parcel'),
          style: TextStyle(fontSize: 17, fontWeight: FontWeight.w600, color: muted),
        ),
      );
    }
    // paper test 16.12.: the parcel is not what the picker looks at while picking — one thin line, the end of the label
    // (as on the sticker), small buttons; a glove beside "+" must still not land on "close" (gap)
    final cs = Theme.of(context).colorScheme;
    final small = isCompact(context);
    final button = OutlinedButton.styleFrom(
      minimumSize: Size(0, small ? 36 : 40),
      padding: const EdgeInsets.symmetric(horizontal: 10),
      visualDensity: VisualDensity.compact,
      textStyle: const TextStyle(fontFamily: kStowSans, fontSize: 14, fontWeight: FontWeight.w600),
    );
    return Material(
      color: cs.surfaceContainerLowest,
      child: Container(
        padding: EdgeInsets.fromLTRB(small ? 10 : 16, 3, small ? 8 : 12, 3),
        decoration: BoxDecoration(
          border: Border(bottom: BorderSide(color: cs.outlineVariant)),
        ),
        child: Row(
          children: [
            Icon(Icons.inventory_2, size: 20, color: c.package),
            const SizedBox(width: 8),
            // the end of the label is always whole (Zebra ×1.15 squeezed it to "…0…"); the buttons give way
            Text.rich(
              TextSpan(
                children: [
                  if (!small)
                    TextSpan(
                      text: '${t('pick.l.parcel')} ',
                      style: TextStyle(fontSize: 14, color: muted),
                    ),
                  TextSpan(text: _end(_sscc!), style: monoStyle(context, 15)),
                ],
              ),
              key: const Key('pick.parcel'),
              maxLines: 1,
              softWrap: false,
            ),
            const SizedBox(width: 8),
            // V-B1: interrupting is not closing (test #67: "Close" was used to break off) — the parcel stays
            // open, the document stays mine, back to the list; the label is scanned again on the return (V-B2).
            // A long language shrinks the words instead of running off the narrow strip.
            Expanded(
              child: OutlinedButton(
                key: const Key('pick.finish_later'),
                style: button,
                onPressed: blocked ? null : _leave,
                child: FittedBox(
                  fit: BoxFit.scaleDown,
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      const Icon(Icons.pause, size: 18),
                      const SizedBox(width: 4),
                      Text(t('pick.finish_later')),
                    ],
                  ),
                ),
              ),
            ),
            SizedBox(width: small ? 20 : 16),
            OutlinedButton(
              key: const Key('pick.close_parcel_now'),
              style: button,
              onPressed: blocked ? null : () => _closeParcel(ask: true),
              child: Text(t('pick.close_btn')),
            ),
          ],
        ),
      ),
    );
  }

  /// V-K6: a tap on the item's name shows its photos, English name, code and EANs — nothing is added to
  /// the main screen for it.
  Widget _itemTap(PickRow row, Widget name) => GestureDetector(
    behavior: HitTestBehavior.opaque,
    onTap: row.itemId == 0 || blocked
        ? null
        : () => Navigator.push(
            context,
            stowRoute(context, (_) => ItemDetailScreen(itemId: row.itemId, name: row.itemName)),
          ),
    child: name,
  );

  Widget _task(PickRow row) {
    final c = context.stowColors;
    final placeDone = _stage == PickStage.item || _stage == PickStage.qty;
    final itemDone = _stage == PickStage.qty;
    final otherPlace =
        placeDone && _scannedPlace != null && _scannedPlace != row.placeCode && _scannedPlace != row.locationCode;
    final placeMark = !placeDone
        ? (_stage == PickStage.place ? StepMark.current : StepMark.todo)
        : (otherPlace ? StepMark.warn : StepMark.done);
    final itemMark = itemDone ? StepMark.done : (_stage == PickStage.item ? StepMark.current : StepMark.todo);
    final current = switch (_stage) {
      PickStage.parcel => c.package,
      PickStage.place => c.locationText,
      PickStage.item => c.articleText,
      _ => null,
    };
    final steps = StepBar(
      current: current,
      steps: [
        (t('pick.l.parcel'), _parcelId == null ? StepMark.current : StepMark.done),
        (t('pick.l.place'), placeMark),
        (t('pick.l.item'), itemMark),
        (t('pick.l.qty'), _stage == PickStage.qty ? StepMark.current : StepMark.todo),
      ],
    );
    // a reader's small screen: the scan bar says what to do, so no step bar; smaller codes
    final small = isCompact(context);
    // paper test 16.12.: what is to be done now is the biggest thing on the card; a step done shrinks to one thin line
    // with a tick, and the item is known by its NAME (the code under it, once).
    final placeCodes = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Text(
          row.placeCode,
          key: const Key('pick.place'),
          style: context.stowText.locationHero.copyWith(color: c.locationText),
        ),
        if (row.locationCode != row.placeCode) Text(row.locationCode, style: monoStyle(context, 18, c.locationText)),
      ],
    );
    final mark = small ? 20.0 : 24.0;
    // another place than the task's: a way back (paper test 16.12.: only ESC on a Zebra led back). On a Zebra it has a
    // line of its own — next to the scanned code it overflowed the card.
    final backTo = otherPlace
        ? OutlinedButton.icon(
            key: const Key('pick.back_to'),
            style: OutlinedButton.styleFrom(
              minimumSize: const Size(0, 44),
              padding: const EdgeInsets.symmetric(horizontal: 10),
              visualDensity: small ? VisualDensity.standard : VisualDensity.compact,
            ),
            onPressed: blocked ? null : _backToPlace,
            icon: const Icon(Icons.undo, size: 20),
            label: Text(t('pick.back_to', {'place': row.placeCode}), overflow: TextOverflow.ellipsis),
          )
        : null;
    final placeRow = Row(
      children: [
        Icon(otherPlace ? Icons.warning : Icons.check_circle, size: mark, color: otherPlace ? c.warn : c.done),
        const SizedBox(width: 8),
        Expanded(
          child: Text(
            _tagCode ?? _scannedPlace ?? row.placeCode,
            key: otherPlace ? const Key('pick.place_other') : const Key('pick.place'),
            overflow: TextOverflow.ellipsis,
            style: monoStyle(context, small ? 17 : 20, c.locationText),
          ),
        ),
        if (backTo != null && !small) backTo,
      ],
    );
    final placeLine = backTo != null && small
        ? Column(
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [placeRow, const SizedBox(height: 4), backTo],
          )
        : placeRow;
    if (_stage == PickStage.qty) {
      return TaskCard(
        children: [
          placeLine,
          SizedBox(height: small ? 2 : 6),
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Icon(Icons.check_circle, size: mark, color: c.done),
              const SizedBox(width: 8),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    _itemTap(
                      row,
                      Text(
                        row.itemName,
                        key: const Key('pick.item_name'),
                        // one line on a reader: the item is already scanned, and Not found/Later (V-M5) need the room
                        maxLines: small ? 1 : 3,
                        overflow: TextOverflow.ellipsis,
                        style: TextStyle(fontSize: small ? 17 : 21, fontWeight: FontWeight.w800),
                      ),
                    ),
                    Text(
                      row.sku,
                      key: const Key('pick.sku'),
                      style: monoStyle(context, small ? 14 : 16, c.articleText),
                    ),
                  ],
                ),
              ),
            ],
          ),
          Divider(height: small ? 8 : 28),
          if (!small) ...[FieldLabel(t('pick.qty_to_pick'), align: TextAlign.center), const SizedBox(height: 8)],
          // "−" goes down to 0 = nothing there (V-M2)
          QtyField(
            controller: _qty,
            uom: row.uom,
            fieldKey: const Key('pick.qty'),
            small: small,
            min: 0,
            max: _most(row),
          ),
          if ((row.packQty ?? 0) > 1)
            ListenableBuilder(
              listenable: _qty,
              builder: (_, _) {
                final text = _packText(row, parseQty(_qty.text));
                return text == null
                    ? const SizedBox.shrink()
                    : Padding(
                        padding: EdgeInsets.only(top: small ? 2 : 8),
                        child: FittedBox(
                          fit: BoxFit.scaleDown,
                          child: Text(
                            text,
                            key: const Key('pick.pack'),
                            maxLines: 1,
                            style: TextStyle(fontSize: small ? 15 : 18, fontWeight: FontWeight.w700, color: c.warn),
                          ),
                        ),
                      );
              },
            ),
          if (!small) ...[
            const SizedBox(height: 16),
            steps,
            if (_rows!.length > 1) ...[
              const SizedBox(height: 8),
              Text(t('pick.left', {'n': _rows!.length}), style: Theme.of(context).textTheme.bodySmall),
            ],
          ],
        ],
      );
    }
    final left = [
      if (_rows!.length > 1) ...[
        SizedBox(height: small ? 4 : 8),
        Text(t('pick.left', {'n': _rows!.length}), style: Theme.of(context).textTheme.bodySmall),
      ],
    ];
    if (_stage == PickStage.parcel) {
      // paper test 16.12.: while the parcel label is to be scanned, nothing else is shown — a visible place code
      // made a new picker scan the place instead of the parcel; place and item appear only at their own step
      return TaskCard(
        children: [
          ScanFocus(
            active: true,
            color: c.package,
            child: Row(
              children: [
                Icon(Icons.inventory_2, size: small ? 40 : 56, color: c.package),
                SizedBox(width: small ? 10 : 14),
                Expanded(
                  child: Text(
                    _openSscc == null ? t('pick.parcel_now') : t('pick.parcel_back', {'sscc': _end(_openSscc!)}),
                    key: const Key('pick.parcel_now'),
                    style: TextStyle(fontSize: small ? 19 : 24, height: 1.2, fontWeight: FontWeight.w800),
                  ),
                ),
              ],
            ),
          ),
          if (!small) ...[const SizedBox(height: 14), steps],
          ...left,
        ],
      );
    }
    final itemNow = _stage == PickStage.item;
    final qtyText = Text.rich(
      TextSpan(
        children: [
          TextSpan(text: row.qty, style: context.stowText.countHero),
          TextSpan(text: ' ${row.uom}', style: context.stowText.countUnit),
        ],
      ),
      key: const Key('pick.qty_to_pick'),
    );
    if (itemNow) {
      // The item is what gets scanned now: its code and its whole name are the big things,
      // across the full width; the quantity (the next step) sits small below.
      return TaskCard(
        children: [
          placeLine,
          SizedBox(height: small ? 4 : 10),
          ScanFocus(
            active: true,
            color: c.article,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                FieldLabel(t('pick.l.item'), color: c.articleText),
                FittedBox(
                  fit: BoxFit.scaleDown,
                  alignment: Alignment.centerLeft,
                  child: Text(
                    row.sku,
                    key: const Key('pick.sku'),
                    style: monoStyle(context, small ? 30 : 38, c.articleText).copyWith(fontWeight: FontWeight.w800),
                  ),
                ),
                SizedBox(height: small ? 2 : 6),
                _itemTap(
                  row,
                  Text(
                    row.itemName,
                    key: const Key('pick.item_name'),
                    maxLines: small ? 4 : 6,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(fontSize: small ? 24 : 30, height: 1.15, fontWeight: FontWeight.w900),
                  ),
                ),
                ..._lineNote(row, small),
                SizedBox(height: small ? 4 : 10),
                Row(
                  crossAxisAlignment: CrossAxisAlignment.end,
                  children: [
                    FieldLabel(t('pick.l.qty')),
                    const SizedBox(width: 10),
                    Text.rich(
                      TextSpan(
                        children: [
                          TextSpan(
                            text: row.qty,
                            style: TextStyle(fontSize: small ? 24 : 30, fontWeight: FontWeight.w900),
                          ),
                          TextSpan(
                            text: ' ${row.uom}',
                            style: TextStyle(fontSize: small ? 16 : 19, fontWeight: FontWeight.w700),
                          ),
                        ],
                      ),
                      key: const Key('pick.qty_to_pick'),
                    ),
                  ],
                ),
              ],
            ),
          ),
          if (!small) ...[const SizedBox(height: 14), steps],
          ...left,
        ],
      );
    }
    final itemText = Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        _itemTap(
          row,
          Text(
            row.itemName,
            key: const Key('pick.item_name'),
            maxLines: 3,
            overflow: TextOverflow.ellipsis,
            style: TextStyle(fontSize: 21 * (small ? 0.8 : 1), height: 1.15, fontWeight: FontWeight.w700),
          ),
        ),
        const SizedBox(height: 2),
        Text(row.sku, key: const Key('pick.sku'), style: monoStyle(context, 17 * (small ? 0.85 : 1), c.articleText)),
        ..._lineNote(row, small),
      ],
    );
    return TaskCard(
      children: [
        if (placeDone)
          placeLine
        else
          ScanFocus(
            active: _stage == PickStage.place,
            color: c.location,
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                FieldLabel(t('pick.l.place'), color: _stage == PickStage.place ? c.locationText : null),
                placeCodes,
              ],
            ),
          ),
        SizedBox(height: small ? 4 : 10),
        ScanFocus(
          active: false,
          color: c.article,
          child: Row(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [FieldLabel(t('pick.l.item')), itemText],
                ),
              ),
              Column(crossAxisAlignment: CrossAxisAlignment.end, children: [FieldLabel(t('pick.l.qty')), qtyText]),
            ],
          ),
        ),
        if (!small) ...[const SizedBox(height: 14), steps],
        ...left,
      ],
    );
  }

  /// The order's note in a panel at the bottom (P1.2): it can be long, so it scrolls; one answer, "Understood"
  /// (Enter takes it too). It is also at the top of the order overview (tap on the header).
  Future<void> _showNote(String note) {
    Sounds.cue(Cue.attention);
    return showModalBottomSheet<bool>(
      context: context,
      isDismissible: false,
      enableDrag: false,
      isScrollControlled: true,
      builder: (ctx) => PadAnswer(
        child: SafeArea(
          top: false,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: [
              const SizedBox(height: 16),
              const Icon(Icons.sticky_note_2, size: 44),
              Text(t('pick.note_title'), textAlign: TextAlign.center, style: Theme.of(ctx).textTheme.titleLarge),
              const SizedBox(height: 8),
              Flexible(
                child: SingleChildScrollView(
                  padding: const EdgeInsets.symmetric(horizontal: 20),
                  child: Text(note, key: const Key('pick.note'), style: const TextStyle(fontSize: 19, height: 1.3)),
                ),
              ),
              Builder(
                builder: (inPanel) => Padding(
                  padding: const EdgeInsets.fromLTRB(20, 12, 20, 20),
                  child: FilledButton.icon(
                    key: const Key('pick.note_ok'),
                    style: StowTheme.answerYes(),
                    onPressed: () => PadAnswer.yes(inPanel),
                    icon: const Icon(Icons.check),
                    label: Text(t('pick.note_ok').toUpperCase()),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  /// The ERP's note on the line (P1.4), under the item; nothing when the line has none.
  List<Widget> _lineNote(PickRow row, bool small) {
    final note = row.lineNote;
    if (note == null) return const [];
    final c = context.stowColors;
    return [
      SizedBox(height: small ? 2 : 6),
      Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Icon(Icons.sticky_note_2, size: small ? 18 : 22, color: c.warn),
          const SizedBox(width: 6),
          Expanded(
            child: Text(
              note,
              key: const Key('pick.line_note'),
              maxLines: small ? 2 : 4,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(fontSize: small ? 15 : 18, height: 1.2, fontWeight: FontWeight.w700),
            ),
          ),
        ],
      ),
    ];
  }

  String _who(Map<String, dynamic> part) {
    final names = [
      for (final w in (part['pickers'] as List? ?? const []))
        if (w != null) '$w',
    ];
    return names.isEmpty ? t('pick.part_nobody') : names.join(', ');
  }

  /// The document is picked: big green confirmation.
  Widget _done() {
    final c = context.stowColors;
    return Card(
      color: c.doneBlock,
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          children: [
            const Icon(Icons.check_circle, size: 96, color: Colors.white),
            const SizedBox(height: 8),
            Text(
              t('common.done'),
              style: const TextStyle(fontSize: 32, fontWeight: FontWeight.w900, color: Colors.white, letterSpacing: 2),
            ),
            const SizedBox(height: 8),
            Text(
              t(_partsLeft.isEmpty ? 'pick.done' : 'pick.part_done', {'no': widget.docNo}),
              textAlign: TextAlign.center,
              style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w700, color: Colors.white),
            ),
            const SizedBox(height: 8),
            Text(
              t('pick.stats', {'places': _total, 'parcels': _parcels + (_parcelId == null ? 0 : 1)}),
              style: const TextStyle(fontSize: 17, color: Colors.white),
            ),
            // test #70: the end must say what is left to do — the parcel is still open
            if (_hasParcel) ...[
              const SizedBox(height: 12),
              Text(
                t('pick.done_close', {'sscc': _end(_sscc ?? _openSscc ?? '')}),
                key: const Key('pick.done_close'),
                textAlign: TextAlign.center,
                style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: Colors.white),
              ),
            ],
            // V-D4: my part is done, the order is not — what is left in the other parts and who picks it
            if (_partsLeft.isNotEmpty) ...[
              const SizedBox(height: 12),
              Text(
                t('pick.parts_left'),
                style: const TextStyle(fontSize: 17, fontWeight: FontWeight.w700, color: Colors.white),
              ),
              for (final p in _partsLeft)
                Text(
                  t('pick.part_left', {
                    'area': p['pick_area'] == null
                        ? t('pick.area_main')
                        : t('pick.area', {'area': '${p['pick_area']}'}),
                    'who': _who(p),
                    'n': p['places_left'],
                  }),
                  key: Key('pick.part_left.${p['pick_area'] ?? ''}'),
                  textAlign: TextAlign.center,
                  style: const TextStyle(fontSize: 17, color: Colors.white),
                ),
            ],
          ],
        ),
      ),
    );
  }
}
