import 'package:flutter_test/flutter_test.dart';
import 'package:stowmesh_scanner/tag_shape.dart';

/// Review v19 H2: the workshop shape of foreign labels matches about every fourth EAN-8, so a code with a correct GS1
/// check digit stays a maker's barcode, the same rule as core.gtin_valid on the server.
void main() {
  const kod = r'[0-9A-V][1-9A-C](0[1-9]|[12][0-9]|3[01])[0-9A-Q][0-9A-V]{3}';

  tearDown(() => tagRe.foreign = const []);

  test('GS1 check digit', () {
    for (final ok in ['21011238', '96385074', '4006381333931', '036000291452', '00012345600012']) {
      expect(gtinValid(ok), isTrue, reason: ok);
    }
    for (final bad in ['21011239', '4006381333932', '2101123', 'TG0000000018', '2A011238']) {
      expect(gtinValid(bad), isFalse, reason: bad);
    }
  });

  test('a valid EAN-8 of the label shape is not a tag', () {
    tagRe.foreign = [kod];
    expect(tagRe.hasMatch('21011238'), isFalse);   // valid EAN-8
    expect(tagRe.hasMatch('21011239'), isTrue);    // wrong check digit: an old label
    expect(tagRe.hasMatch('6C21K8A3'), isTrue);
    expect(tagRe.hasMatch('TG0000000018'), isTrue);
  });

  test('only a code that can be a label is compared with the pattern', () {
    tagRe.foreign = ['[A-Z]+'];
    expect(tagRe.hasMatch('A' * 20), isTrue);
    expect(tagRe.hasMatch('A' * 21), isFalse);
    expect(tagRe.hasMatch('abc'), isFalse);
  });
}
