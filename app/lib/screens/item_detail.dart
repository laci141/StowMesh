import 'dart:typed_data';

import 'package:flutter/material.dart';

import '../app_scope.dart';
import '../theme/stow_theme.dart';
import '../widgets/stow_ui.dart';

/// The item at a glance, from a tap on its name while picking (design/17 V-K6): photos to swipe, the name in the
/// picker's and in English, the code(s) and the EANs. Nothing of it is on the main screen.
class ItemDetailScreen extends StatefulWidget {
  const ItemDetailScreen({super.key, required this.itemId, required this.name});

  final int itemId;
  final String name;

  @override
  State<ItemDetailScreen> createState() => _ItemDetailScreenState();
}

class _ItemDetailScreenState extends State<ItemDetailScreen> {
  Map<String, dynamic>? _item;
  final _photos = <int, Uint8List?>{}; // seq -> bytes (null = could not be loaded)
  String? _error;
  int _page = 0;

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (_item == null && _error == null) _load();
  }

  Future<void> _load() async {
    final t = App.of(context).t;
    try {
      final r = await withSession(context, (s) => s.api!.get('/v1/items/${widget.itemId}', token: s.token));
      if (!mounted) return;
      setState(() {
        _item = r;
        _error = null;
      });
      for (final im in (r['images'] as List? ?? const []).cast<Map<String, dynamic>>()) {
        final seq = im['seq'] as int;
        try {
          final b = await withSession(
              context, (s) => s.api!.bytes('/v1/items/${widget.itemId}/images/$seq', token: s.token));
          if (mounted) setState(() => _photos[seq] = Uint8List.fromList(b));
        } catch (_) {
          if (mounted) setState(() => _photos[seq] = null);
        }
        if (!mounted) return;
      }
    } catch (e) {
      if (mounted) setState(() => _error = errorText(t, e));
    }
  }

  @override
  Widget build(BuildContext context) {
    final t = App.of(context).t;
    final it = _item;
    final small = isCompact(context);
    final muted = Theme.of(context).colorScheme.onSurfaceVariant;
    final c = context.stowColors;
    Widget body;
    if (it == null) {
      body = _error == null
          ? const LinearProgressIndicator()
          : ListView(padding: const EdgeInsets.all(16), children: [
              EmptyState(icon: Icons.wifi_off, title: _error!),
              FilledButton.icon(onPressed: _load, icon: const Icon(Icons.refresh), label: Text(t('common.retry'))),
            ]);
    } else {
      final images = [for (final im in (it['images'] as List? ?? const []).cast<Map<String, dynamic>>()) im['seq'] as int];
      final names = (it['names'] as Map?)?.cast<String, dynamic>() ?? const {};
      final lang = t.lang;
      // the English name (the spec), and the one in the picker's own language if the ERP sends it
      final other = [
        if (names['en'] != null) ('EN', '${names['en']}'),
        if (lang != 'en' && names[lang] != null) (lang.toUpperCase(), '${names[lang]}'),
      ];
      final barcodes = [for (final b in it['barcodes'] as List? ?? const []) '$b'];
      final codes = {
        '${it['sku']}',
        for (final e in it['erp_codes'] as List? ?? const []) '$e',
      };
      final others = [
        for (final x in (it['codes'] as List? ?? const []).cast<Map<String, dynamic>>()) ('${x['kind']}', '${x['code']}'),
      ];
      body = ListView(padding: EdgeInsets.all(small ? 8 : 16), children: [
        if (images.isEmpty)
          Container(
            key: const Key('item.no_photo'),
            height: small ? 90 : 140,
            alignment: Alignment.center,
            child: Column(mainAxisSize: MainAxisSize.min, children: [
              Icon(Icons.no_photography_outlined, size: 40, color: muted),
              Text(t('item.no_photo'), style: TextStyle(color: muted)),
            ]),
          )
        else ...[
          SizedBox(
            height: small ? 200 : 300,
            child: PageView(
              key: const Key('item.photos'),
              onPageChanged: (i) => setState(() => _page = i),
              children: [
                for (final seq in images)
                  _photos.containsKey(seq)
                      ? (_photos[seq] == null
                          ? Icon(Icons.broken_image_outlined, size: 64, color: muted)
                          : Image.memory(_photos[seq]!,
                              key: Key('item.photo.$seq'),
                              fit: BoxFit.contain,
                              errorBuilder: (_, _, _) => Icon(Icons.broken_image_outlined, size: 64, color: muted)))
                      : const Center(child: CircularProgressIndicator()),
              ],
            ),
          ),
          if (images.length > 1)
            Padding(
              padding: const EdgeInsets.only(top: 6),
              child: Text('${_page + 1} / ${images.length}',
                  key: const Key('item.photo_page'), textAlign: TextAlign.center, style: TextStyle(color: muted)),
            ),
        ],
        const SizedBox(height: 12),
        Text('${it['name']}', style: TextStyle(fontSize: small ? 20 : 24, fontWeight: FontWeight.w800)),
        for (final (l, n) in other)
          Padding(
            key: Key('item.name.${l.toLowerCase()}'),
            padding: const EdgeInsets.only(top: 4),
            child: Text.rich(TextSpan(children: [
              TextSpan(text: '$l  ', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w800, color: muted)),
              TextSpan(text: n, style: const TextStyle(fontSize: 18, fontWeight: FontWeight.w600)),
            ])),
          ),
        const Divider(height: 24),
        Text(t('item.code'), style: TextStyle(fontSize: 14, color: muted)),
        for (final code in codes) Text(code, style: monoStyle(context, 20, c.articleText)),
        const SizedBox(height: 10),
        Text(t('item.ean'), style: TextStyle(fontSize: 14, color: muted)),
        if (barcodes.isEmpty) Text('—', style: TextStyle(fontSize: 18, color: muted)),
        for (final b in barcodes) Text(b, key: Key('item.ean.$b'), style: monoStyle(context, 18)),
        // P3.3: other codes from the ERP with their kind (catalogue, PLU, OE, TecDoc…)
        if (others.isNotEmpty) ...[
          const SizedBox(height: 10),
          Text(t('item.other_codes'), style: TextStyle(fontSize: 14, color: muted)),
          for (final (k, v) in others)
            Text.rich(
                key: Key('item.code.$k.$v'),
                TextSpan(children: [
                  TextSpan(text: '${k.toUpperCase()}  ', style: TextStyle(fontSize: 14, fontWeight: FontWeight.w800, color: muted)),
                  TextSpan(text: v, style: monoStyle(context, 18)),
                ])),
        ],
      ]);
    }
    return Scaffold(
      appBar: AppBar(title: Text(widget.name, maxLines: 1, overflow: TextOverflow.ellipsis)),
      body: body,
    );
  }
}
