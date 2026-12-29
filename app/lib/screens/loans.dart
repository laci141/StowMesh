import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../code_kind.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/activity.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// Tools and equipment lent out: who has what and until when. Scanning a borrower card starts lending to that
/// person, scanning a lent item returns it; "Lend" starts with the card.
class LoansScreen extends StatefulWidget {
  const LoansScreen({super.key});

  @override
  State<LoansScreen> createState() => _LoansScreenState();
}

class _LoansScreenState extends State<LoansScreen> with ScanListener, WorkSteps {
  List<Map<String, dynamic>>? _rows;
  int? _itemFilter; // a scanned item lent to more people: only its loans
  String? _returned; // a return written, not said in green yet: the list after it has not come

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    // a return or a loan whose screen was left before its answer: the list read meanwhile is from before it (v23 A2)
    watchRefusalsOf((_) => false, () async {
      await _load();
      if (mounted && refusalUnread) setState(() => _rows = null);
    });
    if (_rows == null && !busy) _load();
  }

  int _loads = 0;

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  Future<void> _load() async {
    final load = ++_loads;
    startBusy();
    try {
      final r = await _get('/v1/loans', {'status': 'open', 'limit': 500});
      if (!mounted || load != _loads) return; // a later reading knows more
      refusalUnread = false;
      setState(() => _rows = (r['rows'] as List).cast<Map<String, dynamic>>());
      if (_returned != null) ok(_returned);
      _returned = null;
    } catch (e) {
      if (load != _loads) return;
      fail(_returned == null ? e : '$_returned. ${errorText(t, e)}');
    } finally {
      if (mounted) setState(() => busy = false);
    }
  }

  /// Without the list nothing says what is lent: "Retry" reads it.
  @override
  Future<void> retry() async {
    setState(() => error = null);
    await _load();
  }

  @override
  bool get canReload => _rows == null && !busy;

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    if (_rows == null) return fail(t('err.network')); // a lent item would be called not lent
    _scan(scan.code.trim());
  }

  /// A borrower card opens lending, a lent item its return; the next screen opens after the lookup (not busy).
  Future<void> _scan(String code) async {
    Map<String, dynamic>? who;
    List<Map<String, dynamic>>? mine;
    await guard(() async {
      // #2 A21: one call — the borrower of a card comes with the answer of /v1/scan
      final s = await scanHere(_get, code, context: 'item', extra: const {'borrower': true});
      if (s.data.containsKey('borrower')) {
        who = s.borrower;
      } else {
        // a server before 0.2.0+50 does not know `borrower`
        final b = await _get('/v1/borrowers', {'ident': code});
        who = (b['rows'] as List).cast<Map<String, dynamic>>().firstOrNull;
      }
      if (who != null) return;
      if (s.isTag) {
        // the tag of a lent piece: exactly its loan
        mine = (_rows ?? const <Map<String, dynamic>>[]).where((l) => l['from_location_code'] == s.code).toList();
        if (mine!.isEmpty) fail(t('loan.not_lent', {'code': code}));
        return;
      }
      final ids = s.itemIds;
      if (ids.isEmpty) return fail(t('loan.unknown', {'code': code}));
      mine = (_rows ?? const <Map<String, dynamic>>[]).where((l) => ids.contains(l['item_id'])).toList();
      if (mine!.isEmpty) fail(t('loan.not_lent', {'code': code}));
    });
    if (!mounted) return;
    if (who != null) return _lend(who);
    final found = mine;
    if (found == null || found.isEmpty) return;
    if (found.length == 1) return _return(found.single);
    setState(() => _itemFilter = found.first['item_id'] as int);
    warn(t('loan.choose'));
  }

  Future<void> _lend([Map<String, dynamic>? borrower]) async {
    setState(() => error = null);
    await Navigator.push(context, stowRoute(context, (_) => LendScreen(borrower: borrower)));
    if (mounted) await guard(_load);
  }

  Future<void> _return(Map<String, dynamic> loan) async {
    setState(() => error = null);
    final message = await Navigator.push<String>(context, stowRoute(context, (_) => LoanReturnScreen(loan: loan)));
    if (!mounted) return;
    _itemFilter = null;
    _returned = message;
    await guard(_load);
    if (_returned == null || !mounted) return;
    // written, only the list did not come: what it shows is from before it
    setState(() => _rows = null);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final rows = [
      for (final l in _rows ?? const <Map<String, dynamic>>[])
        if (_itemFilter == null || l['item_id'] == _itemFilter) l,
    ];
    final can = App.of(context).session.can;
    return WorkScaffold(
      title: t('loan.title'),
      busy: busy,
      error: error,
      actions: [
        IconButton(tooltip: t('common.refresh'), icon: const Icon(Icons.refresh), onPressed: busy ? null : () => guard(_load)),
      ],
      messages: messages(theme),
      scanBar: ScanBar(prompt: t('loan.scan'), kind: ScanKind.article, title: t('loan.scan_title')),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (_rows != null && rows.isEmpty) EmptyState(icon: Icons.handyman_outlined, title: t('loan.empty')),
          if (rows.isNotEmpty) ListHeader(t.n('loan.n', rows.length)),
          for (final l in rows) LoanCard(loan: l, onTap: blocked || !can('return_loan') ? null : () => _return(l)),
        ],
      ),
      primary: can('lend')
          ? FilledButton.icon(
              key: const Key('loan.lend'),
              onPressed: blocked ? null : _lend,
              icon: const Icon(Icons.outbox),
              label: Text(t('loan.lend').toUpperCase()),
            )
          : null,
    );
  }
}

/// One loan: item, borrower, how much is still out, until when (red after the date).
class LoanCard extends StatelessWidget {
  const LoanCard({super.key, required this.loan, this.onTap});

  final Map<String, dynamic> loan;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final c = context.stowColors;
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final due = loan['due_on'] as String?;
    final late = loan['overdue'] == true;
    return ListCard(
      key: Key('loan.${loan['loan_id']}'),
      onTap: onTap,
      leading: Icon(late ? Icons.alarm : Icons.handyman_outlined, size: 30, color: late ? c.error : null),
      trailing: CountOf(value: formatQty('${loan['outstanding_qty']}'), label: '${loan['uom'] ?? ''}'),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('${loan['sku']}', style: monoStyle(context, 20, c.articleText)),
        Text('${loan['borrower_name']} · ${loan['ident']}',
            maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
        if (due != null)
          Text(late ? t('loan.overdue', {'date': due}) : t('loan.due', {'date': due}),
              style: TextStyle(fontSize: 15, color: late ? c.error : muted, fontWeight: late ? FontWeight.w800 : null)),
      ]),
    );
  }
}

enum LendStage { borrower, place, item, qty }

/// Lending: the borrower card (an unknown ID asks for the name — a new borrower), then place – thing – count and
/// optionally the return date. More things can follow for the same person.
class LendScreen extends StatefulWidget {
  const LendScreen({super.key, this.borrower});

  final Map<String, dynamic>? borrower;

  @override
  State<LendScreen> createState() => _LendScreenState();
}

class _LendScreenState extends State<LendScreen> with ScanListener, WorkSteps {
  late LendStage _stage = widget.borrower == null ? LendStage.borrower : LendStage.place;
  late ({int? id, String ident, String name})? _who = widget.borrower == null
      ? null
      : (id: widget.borrower!['borrower_id'] as int, ident: '${widget.borrower!['ident']}', name: '${widget.borrower!['name']}');
  ({int id, String code, bool tag})? _place;
  Map<String, dynamic>? _item;
  DateTime? _due;
  final _qty = TextEditingController();
  final _name = TextEditingController();

  @override
  void dispose() {
    _qty.dispose();
    _name.dispose();
    super.dispose();
  }

  Future<Map<String, dynamic>> _get(String path, [Map<String, Object?> query = const {}]) =>
      withSession(context, (s) => s.api!.get(path, token: s.token, query: query));

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) await _send(step);
  }

  @override
  void onScan(Scan scan) {
    if (blocked) return;
    final code = scan.code.trim();
    switch (_stage) {
      case LendStage.borrower:
        _scanBorrower(code);
      case LendStage.place:
        guard(() => _scanPlace(code));
      case LendStage.item:
      case LendStage.qty:
        guard(() => _scanItem(code));
    }
  }

  Future<void> _scanBorrower(String code) async {
    List<Map<String, dynamic>>? rows;
    await guard(() async => rows = ((await _get('/v1/borrowers', {'ident': code}))['rows'] as List).cast());
    if (rows == null || !mounted) return; // the error is shown
    final b = rows!.firstOrNull;
    if (b != null) {
      setState(() {
        _who = (id: b['borrower_id'] as int, ident: '${b['ident']}', name: '${b['name']}');
        _stage = LendStage.place;
      });
      return ok();
    }
    final name = await _askName(code.toUpperCase());
    if (name == null || !mounted) return;
    setState(() {
      _who = (id: null, ident: code.toUpperCase(), name: name);
      _stage = LendStage.place;
    });
    ok();
  }

  /// Unknown ID: a new borrower with a name, saved with the first loan.
  Future<String?> _askName(String ident) async {
    _name.clear();
    final yes = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.fromLTRB(20, 0, 20, 20 + MediaQuery.viewInsetsOf(ctx).bottom),
        child: SafeArea(
          top: false,
          child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            Row(children: [
              const Icon(Icons.person_add, size: 32),
              const SizedBox(width: 10),
              Text(t('loan.new_borrower'), style: Theme.of(ctx).textTheme.headlineSmall),
            ]),
            const SizedBox(height: 6),
            Text(t('loan.ident', {'ident': ident}), style: monoStyle(ctx, 20)),
            const SizedBox(height: 12),
            TextField(
              key: const Key('loan.name'),
              controller: _name,
              autofocus: true,
              textCapitalization: TextCapitalization.words,
              decoration: InputDecoration(labelText: t('loan.name')),
              onSubmitted: (_) => Navigator.pop(ctx, true),
            ),
            const SizedBox(height: StowSizes.gapPrimary),
            Row(children: [
              Expanded(child: OutlinedButton(onPressed: () => Navigator.pop(ctx, false), child: Text(t('put.cancel')))),
              const SizedBox(width: StowSizes.gapSecondary),
              Expanded(
                flex: 2,
                child: FilledButton(
                  key: const Key('loan.continue'),
                  onPressed: () => Navigator.pop(ctx, true),
                  child: Text(t('loan.continue').toUpperCase()),
                ),
              ),
            ]),
          ]),
        ),
      ),
    );
    if (yes != true) return null;
    final name = _name.text.trim();
    if (name.isEmpty) {
      fail(t('loan.need_name'));
      return null;
    }
    return name;
  }

  Future<void> _scanPlace(String code) async {
    final s = await scanHere(_get, code, context: 'place');
    if (!s.isPlace) return fail(t('pick.unknown_place', {'code': s.code}));
    _takePlace(s);
  }

  void _takePlace(Scanned s) {
    final loc = s.location!;
    final tag = loc['kind'] == 'tag';
    if (tag) suggestQty(_qty, '1');
    setState(() {
      _place = (id: loc['location_id'] as int, code: s.code, tag: tag);
      // a tag names the exact piece: its item is known, only the count is left
      _item = tag
          ? {'item_id': loc['tag_item_id'], 'sku': loc['tag_sku'], 'name': loc['tag_item_name'], 'uom': loc['tag_uom']}
          : null;
      _stage = tag ? LendStage.qty : LendStage.item;
    });
    ok();
  }

  Future<void> _scanItem(String code) async {
    final s = await scanHere(_get, code, context: 'item');
    final item = s.kind == 'item' ? s.items.first : null;
    if (item == null) {
      // a tag (also a sticker of another system, Dielňa KOD, 21.12.) or a place: the place names the goods
      if (s.isPlace) return _takePlace(s);
      if (s.isTag) return fail(t('pick.unknown_place', {'code': s.code}));
      return fail(isWebLink(code) ? t('scan.web_link') : t('ret.unknown_item', {'code': code}));
    }
    suggestQty(_qty, '1');
    setState(() {
      _item = item;
      _stage = LendStage.qty;
    });
    ok();
  }

  /// Keypad: the quantity and Enter = lend (review v16 A2).
  @override
  void onKey(PadKey key) {
    if (!blocked && _stage == LendStage.qty && _item != null) qtyKey(key, _qty, _confirm);
  }

  Future<void> _confirm() async {
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final who = _who!;
    // lent before this screen was left, its answer came after: said once, before the same thing is lent again
    final said = App.of(context).session.writtenAway['lend:${who.ident}'];
    final before = said?.where((g) => g.itemId == _item!['item_id']).firstOrNull;
    if (before != null) {
      said!.remove(before);
      _chooseAgain();
      return fail(t('offline.older_written', {'label': before.label}));
    }
    await _send(WorkStep('lend', {
      'location_id': _place!.id,
      'item_id': _item!['item_id'],
      'qty': qtyText(q),
      if (who.id != null) 'borrower_id': who.id else ...{'ident': who.ident, 'name': who.name},
      if (_due != null) 'due_on': isoDate(_due!),
    }));
  }

  void _chooseAgain() => setState(() {
        _item = null;
        _stage = _place!.tag ? LendStage.place : LendStage.item;
      });

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    final session = App.of(context).session;
    final label = '${step.args['qty']} ${_item!['uom'] ?? ''} · ${_item!['sku']} · ${_place!.code} · ${_who!.name}';
    await guard(() async => r = await run(step, label: label, of: 'lend:${_who!.ident}'));
    if (r != null && !mounted) {
      (session.writtenAway['lend:${_who!.ident}'] ??= []).add((itemId: step.args['item_id'] as int?, label: label, text: ''));
    }
    if (r == null && heldBack != null && mounted) _chooseAgain(); // an older step did it: Confirm again would lend it twice
    if (r == null || !mounted) return;
    final item = _item!;
    final who = _who!;
    setState(() {
      _who = (id: r!['borrower_id'] as int, ident: who.ident, name: who.name);
      _item = null;
      // more things for the same person, usually from the same place; a lent tag is empty now
      _stage = _place!.tag ? LendStage.place : LendStage.item;
    });
    ok(t('loan.lent', {
      'qty': step.args['qty'], 'uom': item['uom'] ?? '', 'sku': item['sku'], 'name': who.name, 'no': r!['loan_no'],
    }));
  }

  ScanBar _scanBar() => switch (_stage) {
        LendStage.borrower =>
          ScanBar(prompt: t('loan.scan_borrower'), kind: ScanKind.article, title: t('loan.scan_borrower_title')),
        LendStage.place => ScanBar(prompt: t('loan.scan_place'), kind: ScanKind.location),
        LendStage.item => ScanBar(prompt: t('loan.scan_item'), kind: ScanKind.article),
        LendStage.qty => ScanBar(prompt: t('iss.qty'), kind: ScanKind.count, label: t('scan.l.count'), title: t('iss.qty')),
      };

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final c = context.stowColors;
    final who = _who;
    final item = _item;
    return WorkScaffold(
      title: t('loan.lend_title'),
      docNo: who?.name,
      busy: busy,
      error: error,
      messages: messages(theme),
      strip: who != null
          ? InfoStrip(
              icon: Icons.badge_outlined,
              iconColor: c.articleText,
              actions: [
                if (_place != null && _stage != LendStage.place)
                  OutlinedButton(
                    key: const Key('loan.other_place'),
                    style: stripButton,
                    onPressed: blocked ? null : () => setState(() => _stage = LendStage.place),
                    child: Text(t('iss.other_place')),
                  ),
              ],
              child: Text(
                [t('loan.ident', {'ident': who.ident}), if (_place != null) _place!.code].join('\n'),
                key: const Key('loan.who'),
                style: const TextStyle(fontSize: 15, height: 1.35, fontWeight: FontWeight.w600),
              ),
            )
          : null,
      scanBar: _scanBar(),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (item != null && _stage == LendStage.qty)
            TaskCard(padding: const EdgeInsets.all(14), children: [
              Text('${item['sku']}', key: const Key('loan.sku'), style: monoStyle(context, 22, c.articleText)),
              Text('${item['name'] ?? ''}', style: const TextStyle(fontSize: 16)),
              const SizedBox(height: 10),
              QtyField(controller: _qty, uom: '${item['uom'] ?? ''}', fieldKey: const Key('loan.qty'), small: true),
              const SizedBox(height: 8),
              Align(
                alignment: Alignment.centerLeft,
                child: TextButton.icon(
                  key: const Key('loan.due'),
                  icon: const Icon(Icons.event),
                  onPressed: blocked
                      ? null
                      : () async {
                          final now = DateTime.now();
                          final d = await pickDate(context, _due ?? now, now, DateTime(now.year + 5));
                          if (d != null && mounted) setState(() => _due = d);
                        },
                  label: Text(_due == null ? t('loan.due_btn') : t('loan.due_set', {'date': isoDate(_due!)})),
                ),
              ),
            ]),
        ],
      ),
      secondary: [
        if (who != null && _stage != LendStage.qty)
          OutlinedButton.icon(
            key: const Key('loan.done'),
            onPressed: blocked ? null : () => Navigator.pop(context),
            icon: const Icon(Icons.check),
            label: Text(t('loan.done')),
          ),
      ],
      primary: _stage == LendStage.qty
          ? FilledButton.icon(
              key: const Key('loan.confirm'),
              onPressed: blocked ? null : _confirm,
              icon: const Icon(Icons.outbox),
              label: Text(t('loan.lend').toUpperCase()),
            )
          : null,
    );
  }
}

/// Returning one loan: how many, in what condition, and where it goes back (damaged only to a quarantine place,
/// blocked there). "Lost" (only with the right) writes the count off as an issue with a reason; nothing is scanned.
class LoanReturnScreen extends StatefulWidget {
  const LoanReturnScreen({super.key, required this.loan});

  final Map<String, dynamic> loan;

  @override
  State<LoanReturnScreen> createState() => _LoanReturnScreenState();
}

class _LoanReturnScreenState extends State<LoanReturnScreen> with ScanListener, WorkSteps {
  late Map<String, dynamic> _loan = widget.loan;
  late final _qty = TextEditingController(text: formatQty('${widget.loan['outstanding_qty']}'));
  String _condition = 'sellable';
  List<Map<String, dynamic>>? _reasons; // issue reasons, loaded when "lost" is chosen
  String? _reason;

  /// Why the last return was held back (an older step may be this work, capability review 446): the typed quantity stays,
  /// so the next one asks with these words.
  String? _held;

  @override
  void dispose() {
    _qty.dispose();
    super.dispose();
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    watchRefusalsOf((_) => false, () => guard(_readLoan));
  }

  /// A return of this loan sent before the screen was opened again is written only now (v23 A2): what is left is less.
  Future<void> _readLoan() async {
    final r = await withSession(
        context, (s) => s.api!.get('/v1/loans', token: s.token, query: const {'status': 'open', 'limit': 500}));
    if (!mounted) return;
    refusalUnread = false;
    final before = formatQty('${_loan['outstanding_qty']}');
    final now = (r['rows'] as List).cast<Map<String, dynamic>>().where((l) => l['loan_id'] == _loan['loan_id']).firstOrNull;
    final left = formatQty('${now?['outstanding_qty'] ?? 0}');
    final held = error != null && error == heldBack; // why the last return was not sent stays
    if (left == before) return held ? null : setState(() => error = null);
    setState(() => _loan = {..._loan, 'outstanding_qty': left});
    if (_qty.text == before || now == null) suggestQty(_qty, left);
    if (held) return;
    if (now == null) return fail(t('loan.not_lent', {'code': _loan['sku']}));
    warn('${_loan['sku']} · ${t('loan.outstanding', {'qty': left, 'uom': _loan['uom'] ?? ''})}');
  }

  @override
  bool get canReload => refusalUnread && !busy;

  @override
  Future<void> retry() async {
    final step = pending;
    if (step != null) return _send(step);
    if (refusalUnread) await guard(_readLoan);
  }

  @override
  void onScan(Scan scan) {
    if (blocked || _condition == 'lost') return;
    if (refusalUnread) return fail(t('err.network')); // what is left is not known
    guard(() => _scanPlace(scan.code.trim().toUpperCase()));
  }

  /// Keypad: the quantity returned; Enter confirms "lost" (a return is confirmed by scanning the place).
  @override
  void onKey(PadKey key) {
    if (!blocked) qtyKey(key, _qty, _condition == 'lost' ? _lose : () async {});
  }

  Future<void> _chooseLost() async {
    setState(() => _condition = 'lost');
    if (_reasons != null) return;
    await guard(() async {
      final r = await withSession(context, (s) => s.api!.get('/v1/issue-reasons', token: s.token));
      if (mounted) setState(() => _reasons = (r['rows'] as List).cast<Map<String, dynamic>>());
    });
  }

  Future<void> _lose() async {
    if (refusalUnread) return fail(t('err.network'));
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final reason = _reason;
    if (reason == null) return fail(t('iss.pick_reason'));
    final l = _loan;
    final name = '${_reasons?.where((r) => r['code'] == reason).firstOrNull?['name'] ?? reason}';
    final yes = await askYesNo(t('loan.lose_q', {
      'qty': qtyText(q), 'uom': l['uom'] ?? '', 'sku': l['sku'], 'reason': name,
    }), careful: _held != null, detail: _held);
    if (yes != true || !mounted) return;
    await _send(WorkStep('lose_loan', {'loan_id': l['loan_id'], 'qty': qtyText(q), 'reason': reason}, item: l['item_id'] as int?));
  }

  Future<void> _scanPlace(String code) async {
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    final s = await scanHere(
      (p, q) => withSession(context, (s) => s.api!.get(p, token: s.token, query: q)),
      code,
      context: 'place',
    );
    final loc = s.isPlace ? s.location! : null;
    if (loc == null) return fail(t('pick.unknown_place', {'code': code}));
    final tag = loc['kind'] == 'tag'; // back into its tag; where the tag lies, the server checks
    if (tag && loc['tag_item_id'] != _loan['item_id']) return fail(t('loan.wrong_tag', {'code': code}));
    if (_condition == 'damaged' && !tag && loc['kind'] != 'quarantine') {
      return fail(t('ret.need_quarantine', {'code': code}));
    }
    if (_held case final held?) {
      final yes = await askYesNo('${t('loan.return_title')}: ${qtyText(q)} ${_loan['uom'] ?? ''} · ${_loan['sku']} · $code?',
          careful: true, detail: held);
      if (yes != true || !mounted) return;
    }
    await _send(WorkStep('return_loan', {
      'loan_id': _loan['loan_id'],
      'qty': qtyText(q),
      'location_id': loc['location_id'],
      'condition': _condition,
    }, item: _loan['item_id'] as int?), code);
  }

  Future<void> _send(WorkStep step, [String? place]) async {
    final l = _loan;
    final r = await run(step,
        label: '${step.args['qty']} ${l['uom'] ?? ''} · ${l['sku']}${place == null ? '' : ' · $place'}', of: 'loan:${l['loan_id']}');
    if (r == null) _held = heldBack ?? _held;
    if (r == null || !mounted) return;
    final args = {'qty': step.args['qty'], 'uom': l['uom'] ?? '', 'sku': l['sku']};
    Navigator.pop(
        context,
        step.command == 'lose_loan'
            ? t('loan.lost_done', {...args, 'no': r['issue_no']})
            : t('loan.returned', {...args, 'place': place ?? ''}));
  }

  Widget _condButton(String cond, IconData icon) {
    final pick = cond == 'lost' ? _chooseLost : () => setState(() => _condition = cond);
    return Expanded(
        child: SizedBox(
          height: 60,
          child: _condition == cond
              ? FilledButton.icon(
                  key: Key('loan.cond.$cond'),
                  onPressed: blocked ? null : pick,
                  icon: Icon(icon),
                  label: Text(t('loan.cond.$cond').toUpperCase()),
                )
              : OutlinedButton.icon(
                  key: Key('loan.cond.$cond'),
                  onPressed: blocked ? null : pick,
                  icon: Icon(icon),
                  label: Text(t('loan.cond.$cond')),
                ),
        ),
      );
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final l = _loan;
    final damaged = _condition == 'damaged';
    final lost = _condition == 'lost';
    final reasons = _reasons;
    final canLose = App.of(context).session.can('lose_loan');
    return WorkScaffold(
      title: t('loan.return_title'),
      docNo: '${l['loan_no']}',
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: lost
          ? null
          : ScanBar(
              prompt: damaged
                  ? t('ret.scan_quarantine')
                  : (l['from_location_kind'] ?? (tagRe.hasMatch('${l['from_location_code']}') ? 'tag' : null)) == 'tag'
                      ? t('loan.scan_back_tag', {'code': l['from_location_code']})
                      : t('loan.scan_back'),
              kind: ScanKind.location),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          LoanCard(loan: l),
          TaskCard(padding: const EdgeInsets.all(14), children: [
            Text(t('loan.outstanding', {'qty': formatQty('${l['outstanding_qty']}'), 'uom': l['uom'] ?? ''}),
                style: const TextStyle(fontSize: 16)),
            const SizedBox(height: 10),
            QtyField(controller: _qty, uom: '${l['uom'] ?? ''}', fieldKey: const Key('loan.return_qty'), small: true),
            const SizedBox(height: 14),
            FieldLabel(t('ret.condition')),
            const SizedBox(height: 6),
            Row(children: [
              _condButton('sellable', Icons.check_circle_outline),
              const SizedBox(width: 10),
              _condButton('damaged', Icons.heart_broken_outlined),
            ]),
            if (canLose) ...[
              const SizedBox(height: 10),
              Row(children: [_condButton('lost', Icons.search_off)]),
            ],
            if (lost && reasons != null && reasons.isEmpty) ...[
              const SizedBox(height: 14),
              Text(t('iss.no_reasons'), style: TextStyle(fontSize: 16, color: context.stowColors.error)),
            ],
            if (lost && reasons != null && reasons.isNotEmpty) ...[
              const SizedBox(height: 14),
              FieldLabel(t('iss.reason')),
              const SizedBox(height: 6),
              Wrap(spacing: 8, runSpacing: 8, children: [
                for (final r in reasons)
                  ChoiceChip(
                    key: Key('loan.reason.${r['code']}'),
                    label: Text('${r['name']}', style: const TextStyle(fontSize: 16)),
                    selected: _reason == r['code'],
                    onSelected: blocked ? null : (_) => setState(() => _reason = r['code'] as String),
                  ),
              ]),
            ],
          ]),
        ],
      ),
      primary: lost
          ? FilledButton.icon(
              key: const Key('loan.lose'),
              onPressed: blocked ? null : _lose,
              icon: const Icon(Icons.remove_circle_outline),
              label: Text(t('loan.lose').toUpperCase()),
            )
          : null,
    );
  }
}
