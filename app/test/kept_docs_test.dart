import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/kept_docs.dart';
import 'package:stowmesh_scanner/step_queue.dart';
import 'package:stowmesh_scanner/steps.dart';

/// Review run 263: the documents kept on the device in files (the widget tests keep them in memory).
void main() {
  late Directory dir;
  setUp(() {
    dir = Directory.systemTemp.createTempSync('kept_docs');
    keptDocsDir = () async => dir;
  });
  tearDown(() => dir.existsSync() ? dir.deleteSync(recursive: true) : null); // dropAll removes it

  QueuedStep step(String qty) => QueuedStep(WorkStep('receive', {'inbound_line_id': 61, 'qty': qty}), 'receipt:7');

  test('a copy, its steps written after it and its codes outlive a new KeptDocs (a restart)', () async {
    final a = KeptDocs()..open('http://s', 1);
    await a.written(step('1'));                           // no copy yet: nothing to add to
    await a.keep('receipt:7', {'lines': []}, included: {'x'}, warehouseId: 3);
    await a.keepCodes('receipt:7', {'warehouse_id': 3, 'answers': {}});
    final s4 = step('4');
    await a.written(s4);
    await a.written(s4);                                  // the same step twice is one step
    await a.written(step('3'));
    File('${dir.path}/${dir.listSync().whereType<File>().firstWhere((f) => f.path.endsWith('.after')).uri.pathSegments.last}')
        .writeAsStringSync('{"step": {"comm', mode: FileMode.append); // cut off when the app was killed

    final b = KeptDocs()..open('http://s', 1);
    final k = (await b.read('receipt:7'))!;
    expect(k.body, {'lines': []});
    expect(k.included, {'x'});
    expect(k.warehouseId, 3);
    expect(k.codes, {'warehouse_id': 3, 'answers': {}});
    expect(k.after.map((q) => q.step.args['qty']), ['4', '3']);

    expect(await (KeptDocs()..open('http://s', 2)).read('receipt:7'), isNull); // another person
    expect(await (KeptDocs()..open('http://other', 1)).read('receipt:7'), isNull); // another server

    await b.keep('receipt:7', {'lines': [1]});            // a new load: the steps are in it
    expect((await b.read('receipt:7'))!.after, isEmpty);
    await b.drop('receipt:7');
    expect(await b.read('receipt:7'), isNull);
  });

  test('a step written late takes the copies it makes out of date, those of another person stay (review run 359)', () async {
    final other = KeptDocs()..open('http://s', 12), k = KeptDocs()..open('http://s', 1);
    Future<void> keepAll() async {
      for (final d in ['pick:3', 'receipt:7', 'list:putaway']) {
        await k.keep(d, {'d': d});
      }
    }

    Future<List<String>> left() async =>
        [for (final d in ['pick:3', 'receipt:7', 'list:putaway']) if (await k.read(d) != null) d];

    await other.keep('pick:3', {'d': 'other'});
    await keepAll();
    await k.stale('pick:3');
    expect(await left(), ['receipt:7', 'list:putaway']);
    await k.stale('tag:TG0000000034');                    // the ramp holds the tags moved
    expect(await left(), ['receipt:7']);
    await keepAll();
    await k.stale('step:1');                              // its document is not known
    expect(await left(), isEmpty);
    expect((await other.read('pick:3'))!.body, {'d': 'other'});
  });

  test('only the last documents stay, and a new registration drops them all', () async {
    final k = KeptDocs(limit: 3)..open('http://s', 1);
    for (var i = 0; i < 5; i++) {
      await k.keep('count:$i', {'i': i});
      await Future<void>.delayed(const Duration(milliseconds: 20)); // their times differ
    }
    expect([for (var i = 0; i < 5; i++) (await k.read('count:$i'))?.body['i']], [null, null, 2, 3, 4]);
    await k.dropAll();
    expect(await k.read('count:4'), isNull);
  });
}
