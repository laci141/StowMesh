// B1 (AI review v19 #2): a suggestion says its building when the warehouse has more ("H1 · A-12-03").
import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/screens/putaway.dart';

Map<String, dynamic> _row(Map<String, Object?> suggestion) => {
      'stock_id': 1,
      'item_id': 2,
      'sku': 'Q-1',
      'item_name': 'Hadica',
      'uom': 'ks',
      'location_id': 3,
      'location_code': 'RAMPA',
      'qty': '4',
      'allocated_qty': '0',
      'suggestion': suggestion,
    };

void main() {
  test('the suggested place and the other places carry their building', () {
    final r = PutRow.fromJson(_row({
      'location_id': 9,
      'location_code': 'A-12-03',
      'building': 'H1',
      'rule': 'empty_near',
      'others': [
        {'location_id': 8, 'location_code': 'B-01-01', 'building': 'H6', 'qty': '2'},
      ],
    }));
    expect(r.suggestCode, 'A-12-03');
    expect(r.suggestPlace, 'H1 · A-12-03');
    expect(r.others, ['H6 · B-01-01 (2 ks)']);
  });

  test('one building: the code alone', () {
    final r = PutRow.fromJson(_row({
      'location_id': 9,
      'location_code': 'R01-02',
      'building': null,
      'rule': 'same_item',
      'others': [],
    }));
    expect(r.suggestPlace, 'R01-02');
  });

  test('no suggestion', () {
    final r = PutRow.fromJson(_row({'location_id': null, 'location_code': null, 'rule': null, 'others': []}));
    expect(r.suggestCode, isNull);
    expect(r.suggestPlace, isNull);
  });
}
