import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:path_provider/path_provider.dart';

import 'step_queue.dart';

/// The directory of the documents kept on the device (tests: none — kept in [KeptDocs.memory]).
Future<Directory> Function() keptDocsDir =
    () async => Directory('${(await getApplicationSupportDirectory()).path}${Platform.pathSeparator}docs');

/// A document as the server last answered it, kept on the device.
class KeptDoc {
  KeptDoc(this.body, this.at, this.included, this.after, this.codes, this.warehouseId);

  final Map<String, dynamic> body;
  final DateTime at;

  /// Steps of the queue the server had written already when [body] was loaded: they are in its totals.
  final Set<String> included;

  /// Steps of the document the server wrote after [body] was loaded, in order: the screen adds them as it adds the
  /// steps still in the queue.
  final List<QueuedStep> after;

  /// The server's answers for the codes of the document ([KnownCodes]).
  final Map<String, dynamic>? codes;

  /// The warehouse the screen scanned in.
  final int? warehouseId;
}

/// B2 offline (review run 263): the last loaded document of each work screen (a receipt, a counted place, an order,
/// a run, their lists) kept on the device for each server and person, so that after a restart while the network is
/// still down the person opens the same document and goes on scanning into the queue. The copy is the server's
/// answer, then every step of the document the server wrote since (appended, a truck of 1 500 lines does not write
/// the receipt again at each scan). A step the screen cannot foretell drops the copy: it is kept again with the next
/// load. A file per document; the last [limit] documents stay; a new registration of the device drops them all.
class KeptDocs {
  KeptDocs({this.limit = 30});

  final int limit;

  /// No file system (widget tests): the "disk" of the process — it outlives a new [KeptDocs] like a file does.
  static final memory = <String, String>{};

  String? _prefix;
  Future<void> _ops = Future.value(); // one after another: a copy and its steps

  /// The documents of [who] on [server].
  void open(String server, int who) => _prefix = '$server|$who';

  void close() => _prefix = null;

  String? _name(String doc) {
    final p = _prefix;
    return p == null ? null : base64Url.encode(utf8.encode('$p|$doc')).replaceAll('=', '');
  }

  Future<T> _serial<T>(Future<T> Function() op) {
    final done = Completer<T>();
    _ops = _ops.then((_) async {
      try {
        done.complete(await op());
      } catch (e, st) {
        done.completeError(e, st);
      }
    });
    return done.future;
  }

  Future<KeptDoc?> read(String doc) => _serial(() async {
        final n = _name(doc);
        if (n == null) return null;
        try {
          final raw = await _read('$n.json');
          if (raw == null) return null;
          final j = jsonDecode(raw) as Map<String, dynamic>;
          final seen = <String>{};
          final after = <QueuedStep>[];
          for (final line in const LineSplitter().convert(await _read('$n.after') ?? '')) {
            try {
              final q = QueuedStep.fromJson(jsonDecode(line));
              if (q != null && seen.add(q.step.id)) after.add(q);
            } on FormatException {
              // the last line cut off when the app was killed: that step is not in the copy
            }
          }
          return KeptDoc(
            j['body'] as Map<String, dynamic>,
            DateTime.parse('${j['at']}'),
            {for (final x in j['included'] as List? ?? const []) '$x'},
            after,
            j['codes'] as Map<String, dynamic>?,
            j['warehouse_id'] as int?,
          );
        } on Object {
          return null; // a broken copy is no copy
        }
      });

  /// The document as the server answered it now; [included]: the waiting steps of the queue already in it.
  Future<void> keep(String doc, Map<String, dynamic> body, {Set<String> included = const {}, int? warehouseId}) =>
      _serial(() async {
        final n = _name(doc);
        if (n == null) return;
        await _write('$n.json', jsonEncode({
          'at': DateTime.now().toUtc().toIso8601String(),
          'body': body,
          'included': included.toList(),
          'warehouse_id': warehouseId,
        }));
        await _delete('$n.after');
        await _trim(n);
      });

  /// The server's answers for the codes of [doc], learnt after it loaded.
  Future<void> keepCodes(String doc, Map<String, dynamic> codes) => _serial(() async {
        final n = _name(doc);
        final raw = n == null ? null : await _read('$n.json');
        if (raw == null) return;
        try {
          await _write('$n.json', jsonEncode({...jsonDecode(raw) as Map<String, dynamic>, 'codes': codes}));
        } on FormatException {
          return;
        }
      });

  /// Lists made of the documents of other steps: the ramp of putaway holds the stock rows and tags its moves are of.
  static bool takes(String kept, String doc) =>
      kept == doc || (kept == 'list:putaway' && (doc.startsWith('stock:') || doc.startsWith('tag:')));

  static const _lists = ['list:putaway'];

  /// The server wrote [q] (of the document [QueuedStep.doc]): added to its copy (and of the lists it is in), if there
  /// is one.
  Future<void> written(QueuedStep q) => _serial(() async {
        for (final doc in [q.doc, for (final l in _lists) if (l != q.doc && takes(l, q.doc)) l]) {
          final n = _name(doc);
          if (n == null || await _read('$n.json') == null) continue;
          await _append('$n.after', '${jsonEncode(q.toJson())}\n');
        }
      });

  /// The copy of [doc] no longer tells what the server has (a step the screen does not foretell).
  Future<void> drop(String doc) => _serial(() async {
        final n = _name(doc);
        if (n == null) return;
        await _delete('$n.json');
        await _delete('$n.after');
      });

  /// The server wrote a step of [doc] the copies do not foretell: the copy of [doc] and of the lists it is in goes. A
  /// step kept apart ('step:…') or null does not say its document: every copy of the person goes (review run 359).
  Future<void> stale(String? doc) => _serial(() async {
        final p = _prefix;
        if (p == null) return;
        final names = <String>[];
        if (doc != null && !doc.startsWith('step:')) {
          names.addAll([_name(doc)!, for (final l in _lists) if (takes(l, doc)) _name(l)!]);
        } else {
          try {
            names.addAll([
              for (final n in jsonDecode(await _read('index') ?? '[]') as List)
                if (utf8.decode(base64Url.decode(base64Url.normalize('$n'))).startsWith('$p|')) '$n',
            ]);
          } on FormatException {
            return _dropFiles(); // a damaged list of the copies: none of them can be told apart
          }
        }
        for (final n in names) {
          await _delete('$n.json');
          await _delete('$n.after');
        }
      });

  /// A new registration of the device: nothing of the old one stays.
  Future<void> dropAll() => _serial(_dropFiles);

  Future<void> _dropFiles() async {
    final d = await _dir();
    if (d == null) return memory.clear();
    try {
      if (d.existsSync()) await d.delete(recursive: true);
    } on FileSystemException {
      // a file held open: dropped with the next registration
    }
  }

  // ---- the files (or the memory of the process)

  Future<Directory?> _dir() async {
    try {
      return await keptDocsDir();
    } on Object {
      return null;
    }
  }

  Future<String?> _read(String name) async {
    final d = await _dir();
    if (d == null) return memory[name];
    final f = File('${d.path}${Platform.pathSeparator}$name');
    return f.existsSync() ? f.readAsString() : null;
  }

  Future<void> _write(String name, String text) async {
    final d = await _dir();
    if (d == null) {
      memory[name] = text;
      return;
    }
    try {
      await d.create(recursive: true);
      final f = File('${d.path}${Platform.pathSeparator}$name');
      final tmp = File('${f.path}.tmp');
      await tmp.writeAsString(text, flush: true);
      await tmp.rename(f.path);
    } on FileSystemException {
      // a full disk: no copy this time, the screen works online as before
    }
  }

  Future<void> _append(String name, String text) async {
    final d = await _dir();
    if (d == null) {
      memory[name] = '${memory[name] ?? ''}$text';
      return;
    }
    try {
      await File('${d.path}${Platform.pathSeparator}$name').writeAsString(text, mode: FileMode.append, flush: true);
    } on FileSystemException {
      // a full disk: the copy no longer tells the totals — dropped below
      await _delete(name.replaceAll('.after', '.json'));
    }
  }

  Future<void> _delete(String name) async {
    final d = await _dir();
    if (d == null) {
      memory.remove(name);
      return;
    }
    try {
      final f = File('${d.path}${Platform.pathSeparator}$name');
      if (f.existsSync()) await f.delete();
    } on FileSystemException {
      // held open: overwritten with the next copy
    }
  }

  /// Only the last [limit] documents stay: [n] is the newest now (the list of all of them, oldest first, is a file too).
  Future<void> _trim(String n) async {
    List<String> names;
    try {
      names = [for (final x in jsonDecode(await _read('index') ?? '[]') as List) '$x'];
    } on FormatException {
      names = [];
    }
    names = [...names.where((x) => x != n), n];
    while (names.length > limit) {
      final old = names.removeAt(0);
      await _delete('$old.json');
      await _delete('$old.after');
    }
    await _write('index', jsonEncode(names));
  }
}
