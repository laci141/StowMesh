import 'dart:io';

/// Removes a temporary directory of a test. On Windows another process (antivirus, indexer) may hold a file just
/// written for a moment: tried again for up to 5 s, then left to the system — the clean-up is not what is tested.
void removeTemp(Directory dir) {
  for (var i = 0; i < 50; i++) {
    try {
      if (dir.existsSync()) dir.deleteSync(recursive: true);
      return;
    } on FileSystemException {
      sleep(const Duration(milliseconds: 100));
    }
  }
}
