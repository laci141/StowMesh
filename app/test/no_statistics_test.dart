import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

void main() {
  // ML Kit (camera scanning) sends usage statistics to Google through this service; the app takes it out of the APK
  test('the APK has no backend for the usage statistics of ML Kit', () {
    final manifest = File('android/app/src/main/AndroidManifest.xml').readAsStringSync();
    expect(
        manifest,
        matches(RegExp(r'<service\s+android:name="com\.google\.android\.datatransport\.runtime\.backends\.'
            r'TransportBackendDiscovery"\s+tools:node="remove"\s*/>')));
  });

  // androidx.emoji2 asks Google Play services for an emoji font on start; the app does not need it
  test('the APK does not ask Google for an emoji font on start', () {
    final manifest = File('android/app/src/main/AndroidManifest.xml').readAsStringSync();
    expect(
        manifest,
        matches(RegExp(r'<meta-data\s+android:name="androidx\.emoji2\.text\.EmojiCompatInitializer"\s+'
            r'tools:node="remove"\s*/>')));
  });

  // image_picker would have Google Play services install their photo picker module
  test('the APK does not ask Google for the photo picker module', () {
    final manifest = File('android/app/src/main/AndroidManifest.xml').readAsStringSync();
    expect(
        manifest,
        matches(RegExp(r'<service\s+android:name="com\.google\.android\.gms\.metadata\.ModuleDependencies"\s+'
            r'tools:node="remove"\s*/>')));
  });
}
