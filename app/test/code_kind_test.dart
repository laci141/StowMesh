import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/code_kind.dart';

void main() {
  test('review v19 V4: a code the server corrected is not taken as a place by any screen', () async {
    Future<Map<String, dynamic>> get(String path, Map<String, Object?> query) async => {
          'code': 'B-05-01',
          'corrected_from': 'B-O5-01',
          'kind': 'location',
          'matches': ['location'],
          'location': {'location_id': 102, 'kind': 'bin', 'code': 'B-05-01'},
          'items': [],
        };
    final s = await scanCode(get, 'B-O5-01', context: 'place');
    expect(s.kind, 'unknown');
    expect(s.isPlace, isFalse);
    expect(s.locationId, isNull);
    expect(s.code, 'B-O5-01');
    expect(s.suggested, 'B-05-01');
  });

  test('an exact place stays a place', () async {
    Future<Map<String, dynamic>> get(String path, Map<String, Object?> query) async => {
          'code': 'B-05-01',
          'corrected_from': null,
          'kind': 'location',
          'matches': ['location'],
          'location': {'location_id': 102, 'kind': 'bin', 'code': 'B-05-01'},
          'items': [],
        };
    final s = await scanCode(get, 'B-05-01', context: 'place');
    expect(s.kind, 'location');
    expect(s.locationId, 102);
    expect(s.suggested, isNull);
  });

  test('AI review v19 #2 A20: a code of the label shape not adopted yet is no tag on any screen', () {
    final foreign = Scanned({'code': '6C21K9B1', 'kind': 'new_tag', 'matches': ['new_tag'], 'items': [], 'adopt': true});
    expect((foreign.adoptable, foreign.isTag, foreign.isPlace), (true, false, false));
    final printed = Scanned({'code': 'TG0000000026', 'kind': 'new_tag', 'matches': ['new_tag'], 'items': [], 'adopt': false});
    expect((printed.adoptable, printed.isTag), (false, true));
  });
}
