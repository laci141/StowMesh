import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';

import '../app_scope.dart';
import '../scan.dart';
import '../steps.dart';
import '../theme/stow_theme.dart';
import '../widgets/scan_bar.dart';
import '../widgets/stow_ui.dart';
import '../widgets/work_steps.dart';

/// Takes a photo of the goods (camera, or [gallery]) as JPEG bytes; null = cancelled. Tests replace it.
typedef TakeGoodsPhoto = Future<Uint8List?> Function({required bool gallery});

TakeGoodsPhoto takeGoodsPhoto = _takeGoodsPhoto;

Future<Uint8List?> _takeGoodsPhoto({required bool gallery}) async {
  // small enough for the upload (5 photos in one step), sharp enough to read a label
  final f = await ImagePicker().pickImage(
    source: gallery ? ImageSource.gallery : ImageSource.camera,
    maxWidth: 1600,
    maxHeight: 1600,
    imageQuality: 80,
    requestFullMetadata: false,
  );
  return f == null ? null : await f.readAsBytes();
}

/// Content type by the first bytes (the server checks the same), null = not a photo the server takes.
String? photoType(Uint8List b) {
  if (b.length > 3 && b[0] == 0xff && b[1] == 0xd8 && b[2] == 0xff) return 'image/jpeg';
  if (b.length > 8 && b[0] == 0x89 && b[1] == 0x50 && b[2] == 0x4e && b[3] == 0x47) return 'image/png';
  if (b.length > 12 && ascii.decode(b.sublist(0, 4), allowInvalid: true) == 'RIFF' &&
      ascii.decode(b.sublist(8, 12), allowInvalid: true) == 'WEBP') {
    return 'image/webp';
  }
  return null;
}

const maxGoodsPhotos = 5;

/// New goods (Z86): goods the warehouse does not know yet. The worker photographs them, scans the maker's barcode
/// and/or sticks our tag and scans it, optionally scans the place where he put them, types the count and saves the
/// row into the queue. The office then assigns or creates the item; a row with a place is received there at once.
/// A code the warehouse already knows is refused here (receive it without a document); the same code already
/// waiting in the queue needs no photo.
class NewGoodsScreen extends StatefulWidget {
  /// From a receipt: the unknown [barcode] scanned there and the ramp the goods lie on; saving goes back with the
  /// message.
  const NewGoodsScreen({super.key, this.barcode, this.place});

  final String? barcode;
  final ({int id, String code})? place;

  @override
  State<NewGoodsScreen> createState() => _NewGoodsScreenState();
}

class _NewGoodsScreenState extends State<NewGoodsScreen> with ScanListener, WorkSteps {
  ({int id, String code})? _place;
  String? _barcode;
  ({String code, int n})? _waitingOf; // waiting rows of new goods of the last scanned code (from /v1/scan, #2 A21)
  String? _tag;
  String? _adopted; // a code of the label shape the person confirmed as a new label (AI review v19 #2 A3)
  Map<String, dynamic>? _item; // a known item: goods not on a receipt (Z90) instead of new goods
  bool _sameWaiting = false;
  String? _held; // why the last save was held back: the goods stay filled in, so the next one asks (capability review 444)
  final List<Uint8List> _photos = [];
  final _qty = TextEditingController(text: '1');
  final _note = TextEditingController();

  @override
  void initState() {
    super.initState();
    _barcode = widget.barcode;
    _place = widget.place;
  }

  @override
  void dispose() {
    _qty.dispose();
    _note.dispose();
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
    FocusManager.instance.primaryFocus?.unfocus();
    final code = scan.code.trim();
    guard(() => _scanCode(code));
  }

  @override
  void onKey(PadKey key) {
    if (blocked) return;
    qtyKey(key, _qty, () async => _save());
  }

  /// The server says what the code is (review v19 H1): a tag for the goods, a place, a known item or a new barcode.
  /// A place only as scanned — a barcode the server reads as a place after a typo correction stays a barcode.
  Future<void> _scanCode(String code) async {
    final s = await scanHere(_get, code, extra: const {'new_goods': true});
    final waiting = s.data['new_goods_waiting'];
    _waitingOf = waiting is int ? (code: code, n: waiting) : null;
    if (s.kind == 'bad_tag') return fail(t('err.bad_tag'));
    if (s.isTag) {
      setState(() => _tag = s.code);
      return ok();
    }
    if (s.kind == 'location') {
      setState(() => _place = (id: s.locationId!, code: s.code));
      return ok();
    }
    if (isWebLink(code)) return fail(t('scan.web_link'));
    if (s.adoptable) return unawaited(_adoptOrBarcode(s.code, code)); // asked after the scan step, not under its busy bar
    if (s.matches.contains('item')) return unawaited(_known(s.items.first)); // asked after the scan step, not under its busy bar
    final item = _item;
    // AI review v19 V13: one choice at a time — a new code instead of the known item only after a yes, never both
    if (item != null) return unawaited(_itemToBarcode(item, code));
    await _setBarcode(code);
  }

  /// A code of the shape of the warehouse's labels: a new label stuck now only after a yes; otherwise it is the maker's
  /// code of the goods (A3).
  Future<void> _adoptOrBarcode(String tag, String code) async {
    if (await askAdopt(tag)) {
      if (!mounted) return;
      setState(() => _tag = _adopted = tag);
      return ok();
    }
    if (!mounted) return;
    final item = _item;
    if (item != null) return _itemToBarcode(item, code);
    await guard(() => _setBarcode(code));
  }

  Future<void> _itemToBarcode(Map<String, dynamic> item, String code) async {
    final yes = await askYesNo(t('ng.replace_item_q', {'sku': item['sku'], 'code': code}), careful: true);
    if (yes != true || !mounted) return fail(t('ng.kept_item', {'sku': item['sku']}));
    await guard(() => _setBarcode(code));
  }

  Future<void> _setBarcode(String code) async {
    final known = _waitingOf;
    // #2 A21: the waiting rows came with the scan; a server before 0.2.0+50 is asked on its own
    final same = known != null && known.code == code
        ? known.n > 0
        : ((await _get('/v1/new-goods', {'barcode': code}))['rows'] as List).isNotEmpty;
    if (!mounted) return;
    setState(() {
      _item = null;
      _barcode = code;
      _sameWaiting = same;
    });
    ok(_sameWaiting ? t('ng.waiting') : null);
  }

  /// A code the warehouse knows is not new goods: offered as goods not on a receipt (Z90) — the same place, tag and
  /// count, no photo; the office pairs them with a receipt from the ERP.
  Future<void> _known(Map<String, dynamic> item) async {
    final args = {'sku': item['sku'], 'name': item['name'] ?? ''};
    if (item['is_active'] == false || !App.of(context).session.can('receive_unexpected')) {
      return fail(t('ng.known', args));
    }
    final yes = await askYesNo(t('ng.known_q', args));
    if (yes != true || !mounted) return;
    setState(() {
      _item = item;
      _barcode = null;
      _sameWaiting = false;
    });
    ok(_place == null ? t('ng.place_needed') : null);
  }

  Future<void> _shoot({required bool gallery}) async {
    if (_photos.length >= maxGoodsPhotos) return fail(t('ng.max_photos', {'n': maxGoodsPhotos}));
    final Uint8List? bytes;
    try {
      bytes = await takeGoodsPhoto(gallery: gallery);
    } catch (e) {
      return fail(e);
    }
    if (bytes == null || !mounted) return;
    if (photoType(bytes) == null) return fail(t('ng.bad_photo'));
    setState(() => _photos.add(bytes!));
  }

  Future<void> _save() async {
    if (pressMeantOld(_qty)) return;
    final item = _item;
    if (item == null && _photos.isEmpty && !_sameWaiting) return fail(t('ng.photo_needed'));
    if (item != null && _place == null) return fail(t('ng.place_needed'));
    final q = parseQty(_qty.text);
    if (q == null) return fail(t('pick.bad_qty'));
    if (_held case final held?) {
      final yes = await askYesNo(held, careful: true, yes: t('ng.save'));
      if (yes != true || !mounted) return;
    }
    final note = _note.text.trim();
    if (item != null) {
      return _send(WorkStep('receive_unexpected', {
        'item_id': item['item_id'],
        'qty': qtyText(q),
        'location_id': _place!.id,
        'tag_code': ?_tag,
        if (_tag != null && _tag == _adopted) 'adopt': true,
        if (note.isNotEmpty) 'note': note,
      }));
    }
    await _send(WorkStep('capture_new_goods', {
      'qty': qtyText(q),
      'barcode': ?_barcode,
      'tag_code': ?_tag,
      if (_tag != null && _tag == _adopted) 'adopt': true,
      'location_id': ?_place?.id,
      if (note.isNotEmpty) 'note': note,
      'photos': [
        for (final p in _photos) {'content_type': photoType(p), 'data_base64': base64Encode(p)},
      ],
    }));
  }

  Future<void> _send(WorkStep step) async {
    Map<String, dynamic>? r;
    // B2 offline (design 20, 4.1): a known item at a scanned place is foretold — it goes into the queue of the device
    // (its own document); a new label and new goods with photos need the server
    final foretold = step.command == 'receive_unexpected' && step.args['adopt'] != true;
    final label = '${formatQty('${step.args['qty']}')} ${_item?['uom'] ?? ''} · ${_item?['sku'] ?? _barcode ?? ''} · ${_place?.code ?? ''}';
    await guard(() async => r = foretold
        ? await runQueued(step, 'unexpected:${step.id}', label: label)
        : await run(step, label: label, of: '${step.command == 'receive_unexpected' ? 'unexpected' : 'new_goods'}:${step.id}'));
    if (r == null && heldBack != null && mounted) {
      _held = heldBack;
      qtyReplaced(_qty); // a press on its way has not read why it was not saved
    }
    if (r == null || !mounted) return;
    final res = r!;
    final args = {'qty': '${step.args['qty']}', 'sku': _item?['sku'], 'place': _place?.code, 'no': res['receipt_no']};
    final text = step.command != 'receive_unexpected'
        ? t('ng.done', {'id': res['new_goods_id']})
        : res['queued'] == true
            ? t('ng.unexpected_kept', args)
            : t(res['status'] == 'waiting' ? 'ng.unexpected_waiting' : 'ng.unexpected_received', args);
    if (widget.barcode != null) {
      _photos.clear(); // saved: nothing unsaved holds the way back
      _barcode = _tag = _item = null;
      Navigator.pop(context, text); // back to the receipt it came from
      return;
    }
    setState(() {
      _place = null;
      _barcode = null;
      _tag = null;
      _item = null;
      _sameWaiting = false;
      _held = null;
      _photos.clear();
      _qty.text = '1';
      _note.clear();
    });
    ok(text);
  }

  /// Photos and codes not saved yet are only on the reader (systematic flow test: Back dropped them without a word).
  bool get _unsaved => _photos.isNotEmpty || _barcode != null || _tag != null || _item != null;

  Future<void> _leave() async {
    final drop = await askYesNo(t('ng.leave_q'), icon: Icons.delete_outline, careful: true,
        detail: t('ng.leave_detail'), yes: t('iss.leave_yes'), no: t('iss.leave_no'));
    if (drop != true || !mounted) return;
    setState(() {
      _photos.clear();
      _barcode = null;
      _tag = null;
      _item = null;
    });
    Navigator.pop(context);
  }

  Widget _line(String key, IconData icon, Color color, String label, String? value, VoidCallback onClear) {
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    return Row(children: [
      Icon(icon, color: value == null ? muted : color),
      const SizedBox(width: 10),
      Expanded(
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text(label, style: TextStyle(fontSize: 13, color: muted)),
          Text(value ?? t('ng.not_scanned'), key: Key('ng.$key'),
              style: value == null ? TextStyle(fontSize: 16, color: muted) : monoStyle(context, 20, color)),
        ]),
      ),
      if (value != null)
        IconButton(
          key: Key('ng.$key.clear'),
          tooltip: t('ng.remove'),
          onPressed: blocked ? null : onClear,
          icon: const Icon(Icons.close),
        ),
    ]);
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final muted = theme.colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    final empty = _photos.isEmpty && _barcode == null && _tag == null && _place == null && _item == null;
    final item = _item;
    return PopScope(
      canPop: !_unsaved,
      onPopInvokedWithResult: (didPop, _) {
        if (!didPop && !blocked) _leave();
      },
      child: WorkScaffold(
      title: t('ng.title'),
      busy: busy,
      error: error,
      messages: messages(theme),
      scanBar: ScanBar(prompt: t('ng.scan'), kind: ScanKind.article),
      body: ListView(
        padding: const EdgeInsets.all(StowSizes.screenPadding),
        children: [
          if (empty)
            Padding(
              padding: const EdgeInsets.only(bottom: 12),
              child: Text(t('ng.hint'), key: const Key('ng.hint'), style: TextStyle(fontSize: 15, color: muted)),
            ),
          if (item != null)
            TaskCard(padding: const EdgeInsets.all(14), children: [
              Row(children: [
                Expanded(child: FieldLabel(t('ng.unexpected'))),
                IconButton(
                  key: const Key('ng.item.clear'),
                  tooltip: t('ng.remove'),
                  onPressed: blocked ? null : () => setState(() => _item = null),
                  icon: const Icon(Icons.close),
                ),
              ]),
              Text('${item['sku']}', key: const Key('ng.item'), style: monoStyle(context, 22, c.articleText)),
              Text('${item['name'] ?? ''}', style: const TextStyle(fontSize: 16)),
              const SizedBox(height: 6),
              Text(t('recv.unexpected_note'), style: TextStyle(fontSize: 15, fontWeight: FontWeight.w700, color: c.warn)),
            ])
          else
          TaskCard(padding: const EdgeInsets.all(14), children: [
            FieldLabel(t('ng.photos', {'n': _photos.length, 'max': maxGoodsPhotos})),
            const SizedBox(height: 8),
            Wrap(spacing: 8, runSpacing: 8, children: [
              for (final (i, p) in _photos.indexed)
                Stack(children: [
                  ClipRRect(
                    borderRadius: BorderRadius.circular(6),
                    child: Image.memory(p, key: Key('ng.photo.$i'), width: 96, height: 96, fit: BoxFit.cover,
                        errorBuilder: (_, _, _) => const SizedBox(width: 96, height: 96)),
                  ),
                  Positioned(
                    right: 0,
                    top: 0,
                    child: IconButton.filledTonal(
                      key: Key('ng.photo.$i.remove'),
                      tooltip: t('ng.remove'),
                      visualDensity: VisualDensity.compact,
                      onPressed: blocked ? null : () => setState(() => _photos.removeAt(i)),
                      icon: const Icon(Icons.close, size: 18),
                    ),
                  ),
                ]),
            ]),
            if (_photos.isEmpty && _sameWaiting)
              Text(t('ng.waiting'), key: const Key('ng.same'), style: TextStyle(fontSize: 15, color: muted)),
            const SizedBox(height: 8),
            Row(children: [
              Expanded(
                child: OutlinedButton.icon(
                  key: const Key('ng.take'),
                  onPressed: blocked || _photos.length >= maxGoodsPhotos ? null : () => _shoot(gallery: false),
                  icon: const Icon(Icons.photo_camera_outlined),
                  label: Text(t('ng.take')),
                ),
              ),
              const SizedBox(width: StowSizes.gapSecondary),
              Expanded(
                child: OutlinedButton.icon(
                  key: const Key('ng.gallery'),
                  onPressed: blocked || _photos.length >= maxGoodsPhotos ? null : () => _shoot(gallery: true),
                  icon: const Icon(Icons.photo_library_outlined),
                  label: Text(t('ng.gallery')),
                ),
              ),
            ]),
          ]),
          const SizedBox(height: 12),
          TaskCard(padding: const EdgeInsets.all(14), children: [
            if (item == null) ...[
              _line('barcode', Icons.view_week, c.articleText, t('ng.barcode'), _barcode,
                  () => setState(() {
                        _barcode = null;
                        _sameWaiting = false;
                      })),
              const Divider(),
            ],
            _line('tag', Icons.sell_outlined, c.locationText, t('ng.tag'), _tag, () => setState(() => _tag = null)),
            const Divider(),
            _line('place', Icons.shelves, c.locationText, t('ng.place'), _place?.code, () => setState(() => _place = null)),
            Text(_place != null ? t('ng.with_place') : item != null ? t('ng.place_needed') : t('ng.no_place'),
                key: const Key('ng.place_hint'),
                style: TextStyle(fontSize: 14, color: muted)),
          ]),
          const SizedBox(height: 12),
          TaskCard(padding: const EdgeInsets.all(14), children: [
            FieldLabel(t('ng.qty')),
            const SizedBox(height: 6),
            QtyField(controller: _qty, uom: '', fieldKey: const Key('ng.qty'), small: true),
            const SizedBox(height: 8),
            ScanThrough(
              controller: _note,
              child: TextField(
                key: const Key('ng.note'),
                controller: _note,
                maxLength: 500,
                decoration: InputDecoration(labelText: t('ng.note'), counterText: ''),
              ),
            ),
          ]),
        ],
      ),
      primary: FilledButton.icon(
        key: const Key('ng.save'),
        onPressed: blocked ? null : _save,
        icon: const Icon(Icons.playlist_add),
        label: Text(t('ng.save').toUpperCase(), overflow: TextOverflow.ellipsis),
      ),
      ),
    );
  }
}
