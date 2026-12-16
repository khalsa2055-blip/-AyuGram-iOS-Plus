from pathlib import Path
import plistlib
import re

def matching_delimiter(source: str, start: int, opening: str, closing: str) -> int:
    depth = 0
    in_string = escaped = line_comment = block_comment = False
    i = start
    while i < len(source):
        ch = source[i]
        nxt = source[i + 1] if i + 1 < len(source) else ""
        if line_comment:
            if ch == "\n":
                line_comment = False
            i += 1
            continue
        if block_comment:
            if ch == "*" and nxt == "/":
                block_comment = False
                i += 2
            else:
                i += 1
            continue
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == "/" and nxt == "/":
            line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            block_comment = True
            i += 2
            continue
        if ch == '"':
            in_string = True
        elif ch == opening:
            depth += 1
        elif ch == closing:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise SystemExit(f"Could not find matching {closing!r} for Swift block at offset {start}")

# This runs after the main AyuGram patch has been applied to Telegram-iOS.
# It hardens the History implementation without changing the upstream patch.
root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
archive = root / "submodules/AyuGramIOS/Sources/AyuGramMediaArchive.swift"
message = root / "submodules/AyuGramIOS/Sources/MessageHistory.swift"
store = root / "submodules/AyuGramIOS/Sources/AyuGramPostboxHistoryStore.swift"
capture = root / "submodules/AyuGramIOS/Sources/AyuGramCaptureService.swift"

# Enable Files → On My iPhone → AyuGram for the app Documents directory.
# Telegram-iOS has both the source Info.plist and the Bazel-specific InfoBazel.plist;
# update both so the final packaged app cannot silently restore UIFileSharingEnabled=false.
plist_paths = [
    root / "Telegram/Telegram-iOS/Info.plist",
    root / "Telegram/Telegram-iOS/InfoBazel.plist",
]
for info_plist in plist_paths:
    if not info_plist.exists():
        raise SystemExit(f"Missing app Info.plist: {info_plist}")
    with info_plist.open("rb") as f:
        plist = plistlib.load(f)
    plist["UIFileSharingEnabled"] = True
    plist["LSSupportsOpeningDocumentsInPlace"] = True
    with info_plist.open("wb") as f:
        plistlib.dump(plist, f, fmt=plistlib.FMT_XML, sort_keys=False)

# Bazel does not package Telegram/Telegram-iOS/Info.plist directly. Its main
# app Info.plist is generated from the TelegramInfoPlist fragment in Telegram/BUILD.
# Patch that generator so the final IPA really contains the Files flags.
build_file = root / "Telegram/BUILD"
if not build_file.exists():
    raise SystemExit(f"Missing Telegram BUILD file: {build_file}")
build_text = build_file.read_text()
build_old = '''    <key>UIFileSharingEnabled</key>
    <false/>
    <key>UILaunchStoryboardName</key>'''
build_new = '''    <key>UIFileSharingEnabled</key>
    <true/>
    <key>LSSupportsOpeningDocumentsInPlace</key>
    <true/>
    <key>UILaunchStoryboardName</key>'''
if build_old in build_text:
    build_text = build_text.replace(build_old, build_new, 1)
elif build_new not in build_text:
    raise SystemExit("TelegramInfoPlist Files flags anchor not found in Telegram/BUILD")
build_file.write_text(build_text)

for p in (archive, message, store, capture):
    if not p.exists():
        raise SystemExit(f"Missing AyuGram history source: {p}")

# The later AyuGram History v4 pass below extends the Codable model and Postbox
# snapshots with sender/deletion metadata. Do not mutate the Postbox constructor
# before those model fields exist; that earlier ordering made the anchor ambiguous.

# Give every captured revision its own immutable media directory. The old path
# reused <account>/<dialog>/<message>/0.ext, so a second edit could point at the
# first edit's media because copyItem was skipped when the filename existed.
archive_text = archive.read_text(encoding="utf-8")
old_signature = """        messageID: Int32,
        resources: [AyuMediaResourceInfo]
"""
new_signature = """        messageID: Int32,
        revisionKey: String? = nil,
        resources: [AyuMediaResourceInfo]
"""
if new_signature not in archive_text:
    if archive_text.count(old_signature) != 1:
        raise SystemExit("Media archive revision signature anchor not unique")
    archive_text = archive_text.replace(old_signature, new_signature, 1)

old_root = """        guard let supportURL = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("AyuGram", isDirectory: true)
            .appendingPathComponent("History", isDirectory: true)
            .appendingPathComponent(String(accountID), isDirectory: true)
            .appendingPathComponent(String(dialogID), isDirectory: true)
            .appendingPathComponent(String(messageID), isDirectory: true) else {
            return (nil, nil)
        }

        do {
            try FileManager.default.createDirectory(at: supportURL, withIntermediateDirectories: true)
"""
new_root = """        guard let messageRoot = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
            .appendingPathComponent("AyuGram", isDirectory: true)
            .appendingPathComponent("History", isDirectory: true)
            .appendingPathComponent(String(accountID), isDirectory: true)
            .appendingPathComponent(String(dialogID), isDirectory: true)
            .appendingPathComponent(String(messageID), isDirectory: true) else {
            return (nil, nil)
        }
        let supportURL = revisionKey.map { messageRoot.appendingPathComponent($0, isDirectory: true) } ?? messageRoot

        do {
            try FileManager.default.createDirectory(at: supportURL, withIntermediateDirectories: true)
"""
if new_root not in archive_text:
    if archive_text.count(old_root) != 1:
        raise SystemExit("Media archive root path anchor not unique")
    archive_text = archive_text.replace(old_root, new_root, 1)
# Archive attempts are idempotent. A message can be captured first by the
# interactive delete path and again when Telegram's server deletion update arrives.
# Reuse the already-copied resource in the stable "deleted" revision folder; never
# remove a good archive merely because MediaBox has since released its source file.
archive_text = archive_text.replace(
    """            ), FileManager.default.fileExists(atPath: sourcePath) else {
                continue
            }""",
    """            ), FileManager.default.fileExists(atPath: sourcePath) else {
                let existingFiles = (try? FileManager.default.contentsOfDirectory(
                    at: supportURL,
                    includingPropertiesForKeys: nil,
                    options: [.skipsHiddenFiles]
                )) ?? []
                if let archivedFile = existingFiles.first(where: { $0.lastPathComponent.hasPrefix("\\(index).") }) {
                    copiedResourceCount += 1
                    if firstPath == nil {
                        firstPath = archivedFile.path
                        firstMimeType = resource.mimeType
                    }
                    continue
                }
                return (nil, nil)
            }""",
    1,
)
archive_text = archive_text.replace(
    """        var firstPath: String?
        var firstMimeType: String?

        for (index, resource) in resources.enumerated() {""",
    """        var firstPath: String?
        var firstMimeType: String?
        var copiedResourceCount = 0

        for (index, resource) in resources.enumerated() {""",
    1,
)
archive_text = archive_text.replace(
    """                if firstPath == nil {
                    firstPath = destinationURL.path
                    firstMimeType = resource.mimeType
                }
            } catch {
                continue
            }
        }

        return (firstPath, firstMimeType)""",
    """                copiedResourceCount += 1
                if firstPath == nil {
                    firstPath = destinationURL.path
                    firstMimeType = resource.mimeType
                }
            } catch {
                return (nil, nil)
            }
        }

        guard copiedResourceCount == resources.count, let firstPath else {
            return (nil, nil)
        }
        return (firstPath, firstMimeType)""",
    1,
)
if "var copiedResourceCount = 0" not in archive_text or "guard copiedResourceCount == resources.count" not in archive_text:
    raise SystemExit("Media archive completeness guard did not apply")
if "first(where: { $0.lastPathComponent.hasPrefix" not in archive_text:
    raise SystemExit("Duplicate deletion archive retry path did not apply")
if "try? FileManager.default.removeItem(at: supportURL)" in archive_text:
    raise SystemExit("Archive retry must not delete previously copied resource files")

archive.write_text(archive_text, encoding="utf-8")

# Keep deleted, edited and explicitly-saved media in distinct immutable folders.
capture_text = capture.read_text(encoding="utf-8")
call_specs = [
    (
        """messageID: message.id.id,
                    resources: resources""",
        """messageID: message.id.id,
                    revisionKey: "deleted",
                    resources: resources""",
        "deleted media archive",
    ),
    (
        """messageID: snapshot.messageID,
                resources: uniqueResources""",
        """messageID: snapshot.messageID,
                revisionKey: "manual-\\(UUID().uuidString)",
                resources: uniqueResources""",
        "manual Save media archive",
    ),
    (
        """messageID: message.id.id,
                resources: mediaCapture.resources""",
        """messageID: message.id.id,
                revisionKey: "edit-\\(editDate)-\\(UUID().uuidString)",
                resources: mediaCapture.resources""",
        "edited media archive",
    ),
]
for old, new, label in call_specs:
    if new in capture_text:
        continue
    count = capture_text.count(old)
    if count != 1:
        raise SystemExit(f"{label} revision-key anchor not unique (found {count})")
    capture_text = capture_text.replace(old, new, 1)
capture.write_text(capture_text, encoding="utf-8")
capture_text = capture.read_text(encoding="utf-8")
save_start = capture_text.index("public static func saveNow")
save_end = capture_text.index("public static func captureEdited", save_start)
save_body = capture_text[save_start:save_end]
old_save_archive = """            mediaPath = archived.path
            mimeType = archived.mimeType"""
new_save_archive = """            guard let archivedPath = archived.path,
                  FileManager.default.fileExists(atPath: archivedPath) else {
                return false
            }
            mediaPath = archivedPath
            mimeType = archived.mimeType"""
if old_save_archive in save_body:
    save_body = save_body.replace(old_save_archive, new_save_archive, 1)
elif "guard let archivedPath = archived.path" not in save_body:
    raise SystemExit("Manual Save archive-success guard anchor not found")
empty_media_anchor = """        }

        let savedSnapshot = AyuMessage("""
empty_media_replacement = """        } else if snapshot.text.isEmpty {
            return false
        }

        let savedSnapshot = AyuMessage("""
if empty_media_anchor in save_body:
    save_body = save_body.replace(empty_media_anchor, empty_media_replacement, 1)
elif "else if snapshot.text.isEmpty" not in save_body:
    raise SystemExit("Manual Save empty-content guard anchor not found")
capture_text = capture_text[:save_start] + save_body + capture_text[save_end:]
capture.write_text(capture_text, encoding="utf-8")

# Migrate settings created by older installed builds.
# Decode current files as-is; if a key introduced by a newer build is missing,
# recursively merge only missing defaults while preserving every stored value.
settings_store = root / "submodules/AyuGramIOS/Sources/AyuSettingsStore.swift"
if not settings_store.exists():
    raise SystemExit(f"Missing AyuGram settings store: {settings_store}")
settings_store_text = settings_store.read_text(encoding="utf-8")
old_settings_load = """        if FileManager.default.fileExists(atPath: url.path) {
            let data = try Data(contentsOf: url)
            self.cached = try decoder.decode(AyuSettings.self, from: data)
        } else {
            self.cached = initial
            try persist(initial)
        }
"""
new_settings_load = """        if FileManager.default.fileExists(atPath: url.path) {
            let data = try Data(contentsOf: url)
            if let decoded = try? decoder.decode(AyuSettings.self, from: data) {
                self.cached = decoded
            } else {
                let defaultsData = try encoder.encode(initial)
                let defaultsObject = try JSONSerialization.jsonObject(with: defaultsData, options: [.fragmentsAllowed])
                let storedObject = try JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed])
                let migratedObject = try Self.mergeLegacyDefaults(defaults: defaultsObject, stored: storedObject)
                let migratedData = try JSONSerialization.data(withJSONObject: migratedObject, options: [.sortedKeys])
                self.cached = try decoder.decode(AyuSettings.self, from: migratedData)
                try persist(self.cached)
            }
        } else {
            self.cached = initial
            try persist(initial)
        }
"""
if old_settings_load in settings_store_text:
    settings_store_text = settings_store_text.replace(old_settings_load, new_settings_load, 1)
elif "Self.mergeLegacyDefaults(defaults: defaultsObject, stored: storedObject)" not in settings_store_text:
    raise SystemExit("Original AyuSettingsStore init migration anchor not found")

migration_method = r"""
    private static func mergeLegacyDefaults(defaults: Any, stored: Any) throws -> Any {
        if stored is NSNull {
            return defaults
        }

        if let defaultObject = defaults as? [String: Any],
           let storedObject = stored as? [String: Any] {
            var merged = defaultObject
            for (key, value) in storedObject {
                switch key {
                case "ghostByAccount":
                    // JSONEncoder stores [Int64: GhostModeSettings] as alternating key/value entries.
                    if let entries = value as? [Any], entries.count % 2 == 0 {
                        let ghostData = try JSONEncoder().encode(GhostModeSettings())
                        let ghostDefaults = try JSONSerialization.jsonObject(with: ghostData, options: [.fragmentsAllowed])
                        var migratedEntries: [Any] = []
                        var index = 0
                        while index < entries.count {
                            migratedEntries.append(entries[index])
                            migratedEntries.append(
                                try Self.mergeLegacyDefaults(defaults: ghostDefaults, stored: entries[index + 1])
                            )
                            index += 2
                        }
                        merged[key] = migratedEntries
                        continue
                    }
                case "regexFilters":
                    if let filters = value as? [[String: Any]] {
                        let filterData = try JSONEncoder().encode(RegexFilter(text: ""))
                        let filterDefaults = try JSONSerialization.jsonObject(with: filterData, options: [.fragmentsAllowed])
                        merged[key] = try filters.map {
                            try Self.mergeLegacyDefaults(defaults: filterDefaults, stored: $0)
                        }
                        continue
                    }
                case "regexFilterExclusions":
                    if let exclusions = value as? [[String: Any]] {
                        let exclusionData = try JSONEncoder().encode(
                            RegexFilterExclusion(dialogID: 0, filterID: UUID())
                        )
                        let exclusionDefaults = try JSONSerialization.jsonObject(with: exclusionData, options: [.fragmentsAllowed])
                        merged[key] = try exclusions.map {
                            try Self.mergeLegacyDefaults(defaults: exclusionDefaults, stored: $0)
                        }
                        continue
                    }
                default:
                    break
                }

                if let defaultValue = defaultObject[key] {
                    merged[key] = try Self.mergeLegacyDefaults(defaults: defaultValue, stored: value)
                } else {
                    merged[key] = value
                }
            }
            return merged
        }

        if let defaultValues = defaults as? [Any],
           let storedValues = stored as? [Any],
           let template = defaultValues.first {
            return try storedValues.map {
                try Self.mergeLegacyDefaults(defaults: template, stored: $0)
            }
        }

        return stored
    }

"""
if "private static func mergeLegacyDefaults(defaults: Any, stored: Any) throws -> Any" not in settings_store_text:
    anchor = "    public var settings: AyuSettings {"
    if settings_store_text.count(anchor) != 1:
        raise SystemExit("AyuSettingsStore class insertion anchor is not unique")
    settings_store_text = settings_store_text.replace(anchor, migration_method + anchor, 1)
settings_store.write_text(settings_store_text, encoding="utf-8")

# One-time per-account migration: deleted-message capture must be ON by default
# for existing installs too. Preserve the user's ability to switch it OFF later:
# the marker is written only after the setting is persisted successfully.
runtime = root / "submodules/AyuGramIOS/Sources/AyuGramRuntime.swift"
if not runtime.exists():
    raise SystemExit(f"Missing AyuGram runtime: {runtime}")
runtime_text = runtime.read_text(encoding="utf-8")
store_method_start = runtime_text.find("    public static func cachedSettingsStore(accountID: Int64) throws -> AyuSettingsStore {")
store_method_end = runtime_text.find("\n    public static func settings(accountID: Int64)", store_method_start)
if store_method_start < 0 or store_method_end < 0:
    raise SystemExit("AyuGram cached settings-store method boundaries not found")
if runtime_text.find("    public static func cachedSettingsStore(accountID: Int64) throws -> AyuSettingsStore {", store_method_start + 1) >= 0:
    raise SystemExit("AyuGram cached settings-store method is ambiguous")

# Serialize first creation, settings migration, and cache insertion as one operation.
# Otherwise a second caller can load stale OFF settings, observe the marker written by
# the first caller, then win the cache race with that stale in-memory settings object.
cached_store_method = """    public static func cachedSettingsStore(accountID: Int64) throws -> AyuSettingsStore {
        settingsLock.lock()
        defer { settingsLock.unlock() }

        if let store = settingsStores[accountID] {
            return store
        }

        let dir = try baseDirectory(accountID: accountID)
        let store = try AyuSettingsStore(url: dir.appendingPathComponent("settings.json"))
        let deletedMessagesAutoSaveMarker = dir.appendingPathComponent("deleted-messages-auto-enabled-v2")
        if !FileManager.default.fileExists(atPath: deletedMessagesAutoSaveMarker.path) {
            try store.update { $0.saveDeletedMessages = true }
            try Data("1".utf8).write(to: deletedMessagesAutoSaveMarker, options: .atomic)
        }

        settingsStores[accountID] = store
        return store
    }
"""
runtime_text = runtime_text[:store_method_start] + cached_store_method + runtime_text[store_method_end:]
cache_method = runtime_text[store_method_start:runtime_text.find("\n    public static func settings(accountID: Int64)", store_method_start)]
if cache_method.count("settingsLock.lock()") != 1 or "defer { settingsLock.unlock() }" not in cache_method:
    raise SystemExit("Cached settings-store initialization is not protected by one scoped lock")
if "deleted-messages-auto-enabled-v2" not in cache_method or 'try store.update { $0.saveDeletedMessages = true }' not in cache_method:
    raise SystemExit("One-time deleted-message auto-enable migration is not inside the cache lock")
if cache_method.index("try store.update { $0.saveDeletedMessages = true }") > cache_method.index("settingsStores[accountID] = store"):
    raise SystemExit("The auto-enable migration must finish before the store is published")
runtime.write_text(runtime_text, encoding="utf-8")
print("Verified serialized per-account store creation and one-time auto-enable migration; explicit later OFF remains respected.")

# Automatic History media stays in Application Support (private app data).
# The visible Documents tree is reserved for explicit manual Save.
# Support common audio/document/video extensions instead of collapsing them to .bin.
s = archive.read_text()
switch_start = '    private static func pathExtension(for mimeType: String?) -> String? {'
start = s.find(switch_start)
if start < 0:
    raise SystemExit("Media extension helper not found")
default_marker = '''        default:
            return nil
        }'''
end = s.find(default_marker, start)
if end < 0:
    raise SystemExit("Media extension default branch not found")
required_cases = [
    '''        case "audio/mpeg":
            return "mp3"
''',
    '''        case "audio/mp4":
            return "m4a"
''',
    '''        case "audio/aac":
            return "aac"
''',
    '''        case "audio/ogg":
            return "ogg"
''',
    '''        case "audio/wav", "audio/x-wav":
            return "wav"
''',
    '''        case "application/pdf":
            return "pdf"
''',
    '''        case "application/zip":
            return "zip"
''',
    '''        case "text/plain":
            return "txt"
''',
    '''        case "application/msword":
            return "doc"
''',
    '''        case "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
            return "docx"
''',
    '''        case "application/vnd.ms-excel":
            return "xls"
''',
    '''        case "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
            return "xlsx"
'''
]
existing = s[start:end]
missing = [case for case in required_cases if case.strip() not in existing]
if missing:
    s = s[:end] + "".join(missing) + s[end:]
archive.write_text(s)

# Add a durable existence check used by the UI/tests before offering a media item.
s = archive.read_text()
enum_needle = '''public enum AyuGramMediaArchive {'''
replacement = '''public enum AyuGramMediaArchive {
    public static func isArchivedFile(_ path: String?) -> Bool {
        guard let path, !path.isEmpty else { return false }
        return FileManager.default.fileExists(atPath: path)
    }
'''
if enum_needle not in s:
    raise SystemExit("AyuGramMediaArchive enum anchor not found")
if "public static func isArchivedFile(_ path: String?) -> Bool" not in s:
    s = s.replace(enum_needle, replacement, 1)
archive.write_text(s)

# Preserve media metadata through the Postbox history copy. This prevents a
# successful capture from being reduced to a text-only row.
store_text = store.read_text(encoding="utf-8")
old_metadata = """                fromID: snapshot.fromID,
                topicID: snapshot.topicID,
"""
new_metadata = """                fromID: snapshot.fromID,
                fromName: snapshot.fromName,
                topicID: snapshot.topicID,
"""
if "fromName: snapshot.fromName" not in store_text:
    if store_text.count(old_metadata) != 1:
        raise SystemExit("Postbox History sender metadata constructor anchor not unique")
    store_text = store_text.replace(old_metadata, new_metadata, 1)

old_deleted_at = """                mimeType: snapshot.mimeType,
                isDeleted: deleted
            )"""
new_deleted_at = """                mimeType: snapshot.mimeType,
                isDeleted: deleted,
                deletedAt: snapshot.deletedAt
            )"""
if "deletedAt: snapshot.deletedAt" not in store_text:
    if store_text.count(old_deleted_at) != 1:
        raise SystemExit("Postbox History deletion timestamp constructor anchor not unique")
    store_text = store_text.replace(old_deleted_at, new_deleted_at, 1)
store.write_text(store_text, encoding="utf-8")

# Keep each immutable revision distinct even when Telegram reports the same edit
# timestamp and text for two media-only edits.
if "existing.mediaPath == value.mediaPath" not in store_text:
    duplicate_anchor = """                && existing.editDate == value.editDate
                && existing.text == value.text
"""
    duplicate_replacement = """                && existing.editDate == value.editDate
                && existing.text == value.text
                && existing.mediaPath == value.mediaPath
                && existing.mimeType == value.mimeType
"""
    if store_text.count(duplicate_anchor) != 1:
        raise SystemExit("Postbox History duplicate detection anchor not unique")
    store_text = store_text.replace(duplicate_anchor, duplicate_replacement, 1)
store.write_text(store_text, encoding="utf-8")

# Every edited revision is reserved synchronously in Telegram's edit transaction.
# Its media is filled in later after the original resource has been fetched and copied.
# Do not deduplicate edited events by second-resolution editDate/text: two real edits
# can happen in the same second, and doing so would discard the newest original.
old_duplicate_gate = "let duplicate = state.messages.contains { existing in"
new_duplicate_gate = "let duplicate = deleted && state.messages.contains { existing in"
if new_duplicate_gate not in store_text:
    if store_text.count(old_duplicate_gate) != 1:
        raise SystemExit("Postbox History duplicate gate anchor is not unique")
    store_text = store_text.replace(old_duplicate_gate, new_duplicate_gate, 1)

update_media_method = """    public static func updateEditedMedia(transaction: Transaction, userID: Int64, fakeID: Int64, mediaPath: String, mimeType: String?) {
        guard FileManager.default.fileExists(atPath: mediaPath) else {
            return
        }
        var state = read(transaction: transaction)
        guard let index = state.messages.firstIndex(where: { $0.userID == userID && $0.fakeID == fakeID && !$0.isDeleted }) else {
            return
        }
        let existing = state.messages[index]
        state.messages[index] = AyuMessage(
            fakeID: existing.fakeID,
            userID: existing.userID,
            dialogID: existing.dialogID,
            peerID: existing.peerID,
            fromID: existing.fromID,
            fromName: existing.fromName,
            topicID: existing.topicID,
            messageID: existing.messageID,
            date: existing.date,
            editDate: existing.editDate,
            text: existing.text,
            mediaPath: mediaPath,
            mimeType: mimeType,
            isDeleted: false,
            deletedAt: existing.deletedAt
        )
        transaction.setPreferencesEntry(key: key, value: PreferencesEntry(state))
    }

"""
update_anchor = """    public static func clearDeleted(transaction: Transaction, userID: Int64, dialogID: Int64, topicID: Int64 = 0) {"""
if "public static func updateEditedMedia(" not in store_text:
    if store_text.count(update_anchor) != 1:
        raise SystemExit("Postbox History media-update insertion anchor is not unique")
    store_text = store_text.replace(update_anchor, update_media_method + update_anchor, 1)
elif "FileManager.default.fileExists(atPath: mediaPath)" not in store_text:
    raise SystemExit("Existing edited-media update method is incomplete")

# Do not reset nextFakeID when the user clears History. A media fetch may still
# be completing for a reserved row; reusing its fakeID could attach an old file
# to a newly-created edit after the clear operation.
old_clear_all = """    public static func clearAll(transaction: Transaction) {
        transaction.setPreferencesEntry(key: key, value: PreferencesEntry(AyuPostboxHistoryState()))
    }"""
new_clear_all = """    public static func clearAll(transaction: Transaction) {
        var state = read(transaction: transaction)
        state.messages.removeAll()
        transaction.setPreferencesEntry(key: key, value: PreferencesEntry(state))
    }"""
if new_clear_all not in store_text:
    if store_text.count(old_clear_all) != 1:
        raise SystemExit("History clearAll monotonic-ID anchor is not unique")
    store_text = store_text.replace(old_clear_all, new_clear_all, 1)
store.write_text(store_text, encoding="utf-8")

# Confirm the History path is connected end-to-end, including metadata and immutable revisions.
store_text = store.read_text(encoding="utf-8")
archive_text = archive.read_text(encoding="utf-8")
capture_text = capture.read_text(encoding="utf-8")
for required in ("fromName: snapshot.fromName", "deletedAt: snapshot.deletedAt"):
    if required not in store_text:
        raise SystemExit(f"Postbox History metadata was dropped: {required}")
if "revisionKey: String? = nil" not in archive_text or "revisionKey.map" not in archive_text:
    raise SystemExit("History media archive does not isolate each captured revision")
if "let duplicate = deleted && state.messages.contains" not in store_text:
    raise SystemExit("Edited revisions must be kept even when timestamps/text match")
if "public static func updateEditedMedia(" not in store_text:
    raise SystemExit("Postbox History cannot attach asynchronously archived media to its reserved revision")
if "state.messages.firstIndex(where: { $0.userID == userID && $0.fakeID == fakeID && !$0.isDeleted })" not in store_text:
    raise SystemExit("Edited-media update must target only the reserved account-scoped non-deleted revision")
clear_start = store_text.find("public static func clearAll(")
clear_end = store_text.find("private static func append(", clear_start)
if clear_start < 0 or clear_end <= clear_start:
    raise SystemExit("History clearAll method boundaries are missing")
clear_body = store_text[clear_start:clear_end]
if "var state = read(transaction: transaction)" not in clear_body or "state.messages.removeAll()" not in clear_body or "AyuPostboxHistoryState()" in clear_body:
    raise SystemExit("Clearing History must preserve the monotonically increasing revision ID")
for required in ('revisionKey: "deleted"', 'revisionKey: "manual-\\(UUID().uuidString)"', 'revisionKey: "edit-\\(editDate)-\\(UUID().uuidString)"'):
    if required not in capture_text:
        raise SystemExit(f"History archive call is missing its revision folder: {required}")

# Fail the build if the backwards-compatible settings migration was bypassed.
settings_store_text = settings_store.read_text(encoding="utf-8")
if "private static func mergeLegacyDefaults(defaults: Any, stored: Any) throws -> Any" not in settings_store_text:
    raise SystemExit("Legacy settings recursive migration helper missing")
if "Self.mergeLegacyDefaults(defaults: defaultsObject, stored: storedObject)" not in settings_store_text:
    raise SystemExit("Legacy settings migration does not decode old settings with defaults")
if "try persist(self.cached)" not in settings_store_text:
    raise SystemExit("Legacy settings migration does not persist migrated settings")

# Fail the build if the hardening was accidentally bypassed.
checks = {
    archive: [
        '.applicationSupportDirectory',
        'case "audio/mpeg":',
        'case "application/pdf":',
        'isArchivedFile'
    ]
}
for p, required_markers in checks.items():
    data = p.read_text()
    for required in required_markers:
        if required not in data:
            raise SystemExit(f"History hardening missing: {required}")

for info_plist in plist_paths:
    with info_plist.open("rb") as f:
        checked_plist = plistlib.load(f)
    if checked_plist.get("UIFileSharingEnabled") is not True or checked_plist.get("LSSupportsOpeningDocumentsInPlace") is not True:
        raise SystemExit(f"Files app integration flags are not enabled in {info_plist}")
print("AyuGram History hardening v3 applied: per-dialog isolation + Saved Messages-style bubbles + real Save action + media persistence + Files integration.")

# Enforce per-dialog History routing and prevent cross-chat leakage.
ui = root / "submodules/TelegramUI/Components/AyuGramSettingsScreen/Sources/AyuGramSettingsScreen.swift"
if not ui.exists():
    raise SystemExit(f"Missing AyuGram History UI source: {ui}")
ui_text = ui.read_text()
for required in [
    "public func ayuGramHistoryScreen(context: AccountContext, dialogID: Int64? = nil)",
    "AyuGramPostboxHistoryStore.filtered(",
    "dialogID: dialogID,"
]:
    if required not in ui_text:
        raise SystemExit(f"Per-dialog History UI contract missing: {required}")

# The context-menu entry lives in TelegramUI. Normalize the action to the
# per-dialog History screen before validating it, so formatting or a previous
# global-history call cannot silently break the routing contract.
context_menu = root / "submodules/TelegramUI/Sources/ChatInterfaceStateContextMenus.swift"
if not context_menu.exists():
    raise SystemExit(f"Missing AyuGram message context menu source: {context_menu}")
context_menu_text = context_menu.read_text()

# Keep the gallery-level Before entry, but give it the same original-media
# preview controller used by the message menu. The UI integration step below
# adds the edit-only guard to this action; deleting it here made that guard
# impossible to apply and caused the simulator/compatibility checks to fail.
before_action_count = context_menu_text.count('ContextMenuActionItem(text: "Before"')
if before_action_count != 1:
    raise SystemExit(f"Expected one base gallery Before action before UI integration; found {before_action_count}")
context_menu_text = context_menu_text.replace(
    "AyuGramOriginalPreviewController",
    "AyuGramOriginalMediaPreviewController"
)
context_menu_text = context_menu_text.replace(
    "AyuGramOriginalPreviewItem",
    "AyuGramOriginalMediaPreviewItem"
)
if "AyuGramOriginalMediaPreviewController" not in context_menu_text:
    raise SystemExit("Gallery Before preview controller was not normalized")
if "AyuGramOriginalPreviewController" in context_menu_text or "AyuGramOriginalPreviewItem" in context_menu_text:
    raise SystemExit("Legacy Before preview controller names remain")
# Normalize the QuickLook import across the Telegram baseline and AyuGram patch.
# The baseline may already import QuickLook; keep exactly one import and add it
# only when neither source supplied it.
context_lines = context_menu_text.splitlines(keepends=True)
normalized_lines = []
quicklook_seen = False
for line in context_lines:
    if line.strip() == "import QuickLook":
        if quicklook_seen:
            continue
        quicklook_seen = True
    normalized_lines.append(line)
if not quicklook_seen:
    import_index = next(
        (index + 1 for index, line in enumerate(normalized_lines) if line.strip() == "import UIKit"),
        0
    )
    normalized_lines.insert(import_index, "import QuickLook\n")
context_menu_text = "".join(normalized_lines)
if sum(line.strip() == "import QuickLook" for line in context_menu_text.splitlines()) != 1:
    raise SystemExit("Could not normalize exactly one QuickLook import")
if "ayuGramHistoryScreen(context: context" not in context_menu_text:
    raise SystemExit("AyuGram History context-menu action is missing")
context_menu_text = context_menu_text.replace(
    "ayuGramHistoryScreen(context: context)",
    "ayuGramHistoryScreen(context: context, dialogID: message.id.peerId.toInt64())"
)
context_menu.write_text(context_menu_text)
if "ayuGramHistoryScreen(context: context, dialogID: message.id.peerId.toInt64())" not in context_menu_text:
    raise SystemExit("Per-dialog History context-menu routing is missing")


# Capture only completed local resources before strict archival. Telegram photo messages
# expose multiple representations; requiring every representation to be cached made a
# single missing thumbnail/size discard an otherwise available original. Prefer the
# largest complete photo representation, and include files only when fully local.
delete_source = root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessages.swift"
state_utils = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
capture_pattern = re.compile(
    r"(?m)^(?P<indent> *)if let image = media as\? TelegramMediaImage \{\n"
    r"(?P=indent)    for representation in image\.representations\.sorted\(by: \{\n"
    r"(?P=indent)        Int64\(\$0\.dimensions\.width\) \* Int64\(\$0\.dimensions\.height\)\n"
    r"(?P=indent)            > Int64\(\$1\.dimensions\.width\) \* Int64\(\$1\.dimensions\.height\)\n"
    r"(?P=indent)    \}\) \{\n"
    r"(?P=indent)        resources\.append\(AyuMediaResourceInfo\(id: representation\.resource\.id\.stringRepresentation, mimeType: \"image/jpeg\"\)\)\n"
    r"(?P=indent)    \}\n"
    r"(?P=indent)\} else if let file = media as\? TelegramMediaFile \{\n"
    r"(?P=indent)    resources\.append\(AyuMediaResourceInfo\(id: file\.resource\.id\.stringRepresentation, mimeType: file\.mimeType\)\)\n"
    r"(?P=indent)\}"
)
def prefer_completed_resources(source_text, label):
    def replacement(match):
        indent = match.group("indent")
        lines = [
            f"{indent}if let image = media as? TelegramMediaImage {{",
            f"{indent}    let availableRepresentation = image.representations.sorted(by: {{",
            f"{indent}        Int64($0.dimensions.width) * Int64($0.dimensions.height)",
            f"{indent}            > Int64($1.dimensions.width) * Int64($1.dimensions.height)",
            f"{indent}    }}).first(where: {{ mediaBox.completedResourcePath($0.resource) != nil }})",
            f"{indent}    if let representation = availableRepresentation {{",
            f'{indent}        resources.append(AyuMediaResourceInfo(id: representation.resource.id.stringRepresentation, mimeType: "image/jpeg"))',
            f"{indent}    }}",
            f"{indent}}} else if let file = media as? TelegramMediaFile {{",
            f"{indent}    if mediaBox.completedResourcePath(file.resource) != nil {{",
            f"{indent}        resources.append(AyuMediaResourceInfo(id: file.resource.id.stringRepresentation, mimeType: file.mimeType))",
            f"{indent}    }}",
            f"{indent}}}"
        ]
        return "\n".join(lines)
    updated, count = capture_pattern.subn(replacement, source_text)
    if count == 0:
        required = (
            "first(where: { mediaBox.completedResourcePath($0.resource) != nil })",
            "if mediaBox.completedResourcePath(file.resource) != nil {"
        )
        if all(token in source_text for token in required):
            return source_text
        raise SystemExit(f"Could not update completed-media selection in {label}")
    if count != 1:
        raise SystemExit(f"Expected one media selection block in {label}, found {count}")
    return updated

for capture_path in (delete_source, state_utils):
    if not capture_path.exists():
        raise SystemExit(f"Missing Telegram media capture source: {capture_path}")
    source_text = capture_path.read_text(encoding="utf-8")
    source_text = prefer_completed_resources(source_text, str(capture_path))
    for required in (
        "first(where: { mediaBox.completedResourcePath($0.resource) != nil })",
        "if mediaBox.completedResourcePath(file.resource) != nil {"
    ):
        if required not in source_text:
            raise SystemExit(f"Completed local media fallback missing in {capture_path}: {required}")
    capture_path.write_text(source_text, encoding="utf-8")

print("Verified deleted/edit capture selects the largest complete local photo or complete file before archival.")


# Extract the existing message/media snapshot logic so each Telegram delete route
# invokes one identical capture implementation before its deletion operation.
delete_source = root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessages.swift"
if not delete_source.exists():
    raise SystemExit(f"Missing Telegram delete implementation: {delete_source}")
delete_source_text = delete_source.read_text(encoding="utf-8")
delete_function_marker = "public func _internal_deleteMessages("
capture_marker = "    if let ayuAccountID {\n"
if "public func _internal_captureDeletedMessages(" not in delete_source_text:
    function_start = delete_source_text.find(delete_function_marker)
    if function_start < 0:
        raise SystemExit("Could not locate _internal_deleteMessages for capture extraction")
    capture_start = delete_source_text.find(capture_marker, function_start)
    capture_end = delete_source_text.find("\n\n    var resourceIds", capture_start)
    if capture_start < 0 or capture_end < 0:
        raise SystemExit("Could not extract the existing deleted-message capture block")
    capture_block = delete_source_text[capture_start:capture_end]
    body = capture_block[len(capture_marker):]
    if not body.endswith("\n    }"):
        raise SystemExit("Existing deleted-message capture block has an unexpected shape")
    body = body[:-len("\n    }")]
    helper_body = "\n".join(
        line[4:] if line.startswith("    ") else line
        for line in body.splitlines()
    )
    helper = (
        "public func _internal_captureDeletedMessages(transaction: Transaction, mediaBox: MediaBox, ids: [MessageId], ayuAccountID: Int64) {\n"
        + helper_body
        + "\n}\n\n"
    )
    capture_call = """    if let ayuAccountID {
        _internal_captureDeletedMessages(transaction: transaction, mediaBox: mediaBox, ids: ids, ayuAccountID: ayuAccountID)
    }"""
    delete_source_text = (
        delete_source_text[:capture_start]
        + capture_call
        + delete_source_text[capture_end:]
    )
    function_start = delete_source_text.find(delete_function_marker)
    delete_source_text = (
        delete_source_text[:function_start]
        + helper
        + delete_source_text[function_start:]
    )
elif "_internal_captureDeletedMessages(transaction: transaction, mediaBox: mediaBox, ids: ids, ayuAccountID: ayuAccountID)" not in delete_source_text:
    raise SystemExit("Existing deleted-message capture helper is not called by the normal delete path")
delete_source.write_text(delete_source_text, encoding="utf-8")

# Server-delivered deletion updates are replayed through AccountStateManagementUtils,
# not only the user's local delete button. Pass the account ID there too, otherwise
# _internal_deleteMessages receives nil and silently skips automatic History capture.
state_utils = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
if not state_utils.exists():
    raise SystemExit(f"Missing Telegram state utility source: {state_utils}")
state_utils_text = state_utils.read_text()
old_delete_event = """            case let .DeleteMessages(ids):
                _internal_deleteMessages(transaction: transaction, mediaBox: mediaBox, ids: ids, manualAddMessageThreadStatsDifference: { id, add, remove in
                    addMessageThreadStatsDifference(threadKey: id, remove: remove, addedMessagePeer: nil, addedMessageId: nil, isOutgoing: false)
                })
                deletedMessageIds.append(contentsOf: ids.map { .messageId($0) })"""
new_delete_event = """            case let .DeleteMessages(ids):
                _internal_deleteMessages(transaction: transaction, mediaBox: mediaBox, ids: ids, manualAddMessageThreadStatsDifference: { id, add, remove in
                    addMessageThreadStatsDifference(threadKey: id, remove: remove, addedMessagePeer: nil, addedMessageId: nil, isOutgoing: false)
                }, ayuAccountID: accountPeerId.toInt64())
                deletedMessageIds.append(contentsOf: ids.map { .messageId($0) })"""
if old_delete_event in state_utils_text:
    state_utils_text = state_utils_text.replace(old_delete_event, new_delete_event, 1)
elif new_delete_event not in state_utils_text:
    raise SystemExit("Could not wire account ID into server-delivered delete events")

# Telegram also reports some private-chat deletions through global message IDs.
# The stock branch deletes those messages without going through _internal_deleteMessages.
old_global_delete = """            case let .DeleteMessagesWithGlobalIds(ids):
                var resourceIds: [MediaResourceId] = []"""
new_global_delete = """            case let .DeleteMessagesWithGlobalIds(ids):
                let messageIds = transaction.messageIdsForGlobalIds(ids)
                _internal_captureDeletedMessages(transaction: transaction, mediaBox: mediaBox, ids: messageIds, ayuAccountID: accountPeerId.toInt64())
                var resourceIds: [MediaResourceId] = []"""
if old_global_delete in state_utils_text:
    state_utils_text = state_utils_text.replace(old_global_delete, new_global_delete, 1)
elif new_global_delete not in state_utils_text:
    raise SystemExit("Could not wire global-ID server deletions into automatic History")
state_utils.write_text(state_utils_text)

# Guard against regressions in the actual server-update deletion path.
case_marker = "case let .DeleteMessages(ids):"
if case_marker not in state_utils_text:
    raise SystemExit("Server-delivered DeleteMessages event handler not found")
delete_event_block = state_utils_text.split(case_marker, 1)[1].split("case let .UpdateMinAvailableMessage", 1)[0]
delete_source = root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessages.swift"
if not delete_source.exists() or "AyuGramCaptureService.captureDeleted(" not in delete_source.read_text():
    raise SystemExit("Automatic deleted-message capture service is not integrated")
if "ayuAccountID: accountPeerId.toInt64()" not in delete_event_block:
    raise SystemExit("Automatic History is not enabled for server-delivered deleted-message updates")
global_delete_marker = "case let .DeleteMessagesWithGlobalIds(ids):"
if global_delete_marker not in state_utils_text:
    raise SystemExit("Global-ID server deletion handler not found")
global_delete_block = state_utils_text.split(global_delete_marker, 1)[1].split("case let .DeleteMessages(ids):", 1)[0]
if "transaction.messageIdsForGlobalIds(ids)" not in global_delete_block or "_internal_captureDeletedMessages(" not in global_delete_block:
    raise SystemExit("Global-ID server deletion events are not captured before Postbox removes their messages")
if "_internal_captureDeletedMessages(transaction: transaction, mediaBox: mediaBox, ids: ids, ayuAccountID: ayuAccountID)" not in delete_source.read_text(encoding="utf-8"):
    raise SystemExit("Normal deletion path is not using the shared deleted-message capture helper")
print("Verified both direct/server DeleteMessages and server DeleteMessagesWithGlobalIds capture before deletion.")

for required in [
    "AyuGram Save",
    "AyuGram Transfer to Saved Messages",
    "AyuGramCaptureService.saveNow(",
    "enqueueMessages(",
]:
    if required not in context_menu_text:
        raise SystemExit(f"AyuGram manual-save/transfer action missing: {required}")


# Keep History out of AyuGram Preferences; only the group/profile More menu opens it.
old_settings_history_entries = """        .history,
        .clearDeletedHistory,
"""
if old_settings_history_entries in ui_text:
    ui_text = ui_text.replace(old_settings_history_entries, "", 1)
elif ".clearDeletedHistory," in ui_text.split("private func ayuSettingsEntries", 1)[1].split("public func ayuGramSettingsScreen", 1)[0]:
    raise SystemExit("Could not remove History shortcut from AyuGram Preferences")

ui_text = ui_text.replace(
    'let title = dialogID == nil ? "AyuGram History" : "Group History"',
    'let title = "AyuGram History"',
    1
)
ui.write_text(ui_text)

smoke = root / "submodules/AyuGramIOS/Sources/AyuGramSmokeTest.swift"
if not smoke.exists():
    raise SystemExit(f"Missing AyuGram smoke test: {smoke}")
smoke_text = smoke.read_text()
anchor = '        add("history display labels") {'
test = '''        add("History media storage boundary") {
            let documentsRoot = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
                .appendingPathComponent("Telegram", isDirectory: true)
            let supportRoot = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?
                .appendingPathComponent("AyuGram", isDirectory: true)
                .appendingPathComponent("History", isDirectory: true)
            let documentsPath = documentsRoot?.standardizedFileURL.path ?? ""
            let supportPath = supportRoot?.standardizedFileURL.path ?? ""
            let appSupportPath = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first?.standardizedFileURL.path ?? ""
            let ok = !documentsPath.isEmpty
                && !supportPath.isEmpty
                && supportPath.hasPrefix(appSupportPath)
                && !supportPath.hasPrefix(documentsPath)
            return (ok, ok ? "automatic History media stays app-private; Documents is reserved for explicit Save" : "History media storage boundary failed")
        }

        add("per-dialog history isolation") {
            let firstDialog: Int64 = 900_000_000 + Int64(abs(accountID % 10_000))
            let secondDialog = firstDialog + 777
            let isolationMessageIDBase = Int32(1_800_000_000) + abs(Int32(accountID % 10_000))
            let firstMessage = AyuMessage(fakeID: 0, userID: accountID, dialogID: firstDialog, peerID: firstDialog, fromID: accountID, messageID: isolationMessageIDBase + 10, date: Int32(Date().timeIntervalSince1970), text: "AyuGram dialog A", isDeleted: true)
            let secondMessage = AyuMessage(fakeID: 0, userID: accountID, dialogID: secondDialog, peerID: secondDialog, fromID: accountID, messageID: isolationMessageIDBase + 11, date: Int32(Date().timeIntervalSince1970), text: "AyuGram dialog B", isDeleted: true)
            _ = AyuGramPostboxHistoryStore.appendDeleted(transaction: transaction, messages: [firstMessage, secondMessage])
            let firstRows = AyuGramPostboxHistoryStore.filtered(transaction: transaction, userID: accountID, dialogID: firstDialog, kind: .deleted, limit: 50)
            let secondRows = AyuGramPostboxHistoryStore.filtered(transaction: transaction, userID: accountID, dialogID: secondDialog, kind: .deleted, limit: 50)
            let firstOnly = firstRows.contains { $0.text == firstMessage.text } && !firstRows.contains { $0.text == secondMessage.text }
            let secondOnly = secondRows.contains { $0.text == secondMessage.text } && !secondRows.contains { $0.text == firstMessage.text }
            let ok = firstOnly && secondOnly
            return (ok, ok ? "each dialog sees only its own deleted history" : "dialog history isolation failed")
        }

'''
test += '''        add("History → Saved media set") {
            let dialogID = Int64(9_810_000) + abs(accountID % 100_000)
            let messageID = Int32(1_710_000_000) + abs(Int32(accountID % 10_000))
            let tempRoot = FileManager.default.temporaryDirectory.appendingPathComponent("ayugram-history-media-set", isDirectory: true)
            try FileManager.default.createDirectory(at: tempRoot, withIntermediateDirectories: true)
            defer { try? FileManager.default.removeItem(at: tempRoot) }

            let first = tempRoot.appendingPathComponent("0.jpg")
            let second = tempRoot.appendingPathComponent("1.mp4")
            try Data("one".utf8).write(to: first, options: .atomic)
            try Data("two".utf8).write(to: second, options: .atomic)

            let message = AyuMessage(fakeID: 0, userID: accountID, dialogID: dialogID, peerID: dialogID, fromID: accountID, messageID: messageID, date: Int32(Date().timeIntervalSince1970), text: "AyuGram media-set smoke", mediaPath: first.path, mimeType: "image/jpeg", isDeleted: true)
            let saved = AyuGramMediaArchive.saveToSaved(message: message)
            let savedRoot = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
                .appendingPathComponent("Telegram", isDirectory: true)
                .appendingPathComponent("AyuGram", isDirectory: true)
                .appendingPathComponent("saved", isDirectory: true)
                .appendingPathComponent("Media", isDirectory: true)
            let firstSaved = savedRoot?.appendingPathComponent("message-\\(messageID)-media-1.jpg")
            let secondSaved = savedRoot?.appendingPathComponent("message-\\(messageID)-media-2.mp4")
            let ok = saved
                && (firstSaved.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)
                && (secondSaved.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)
            if let cleanup = savedRoot?.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent() {
                try? FileManager.default.removeItem(at: cleanup)
            }
            return (ok, ok ? "all archived media files copied to saved/media" : "Saved media set copy failed")
        }
        add("History → Saved copy") {
            let dialogID = Int64(9_800_000) + abs(accountID % 100_000)
            let messageID = Int32(1_700_000_000) + abs(Int32(accountID % 10_000))
            let temp = FileManager.default.temporaryDirectory.appendingPathComponent("ayugram-history-smoke-\\(accountID)-\\(messageID).jpg")
            try Data("ayugram-smoke-media".utf8).write(to: temp, options: .atomic)
            defer { try? FileManager.default.removeItem(at: temp) }

            let message = AyuMessage(
                fakeID: 0,
                userID: accountID,
                dialogID: dialogID,
                peerID: dialogID,
                fromID: accountID,
                messageID: messageID,
                date: Int32(Date().timeIntervalSince1970),
                text: "AyuGram saved smoke test",
                mediaPath: temp.path,
                mimeType: "image/jpeg",
                isDeleted: true
            )
            let saved = AyuGramMediaArchive.saveToSaved(message: message)
            let savedRoot = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
                .appendingPathComponent("Telegram", isDirectory: true)
                .appendingPathComponent("AyuGram", isDirectory: true)
                .appendingPathComponent("saved", isDirectory: true)
            let savedMedia = savedRoot?.appendingPathComponent("Media").appendingPathComponent("message-\\(messageID)-media.jpg")
            let savedMetadata = savedRoot?.appendingPathComponent("Messages").appendingPathComponent("message-\\(messageID).json")
            let ok = saved
                && (savedMedia.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)
                && (savedMetadata.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)
            return (ok, ok ? "media and metadata copied to Documents/AyuGram/saved" : "Saved copy failed")
        }

'''
if anchor not in smoke_text:
    raise SystemExit("Smoke test insertion anchor not found")
smoke.write_text(smoke_text.replace(anchor, test + anchor, 1))

# Runtime regression coverage for false-positive saves and same-time media-only edits.
smoke_text = smoke.read_text(encoding="utf-8")
missing_media_test = """        add("History → Saved rejects missing media") {
            let dialogID = Int64(9_820_000) + abs(accountID % 100_000)
            let messageID = Int32(1_720_000_000) + abs(Int32(accountID % 10_000))
            let missingPath = FileManager.default.temporaryDirectory
                .appendingPathComponent("ayu-missing-\\(accountID)-\\(messageID).jpg").path
            try? FileManager.default.removeItem(atPath: missingPath)
            let message = AyuMessage(
                fakeID: 0, userID: accountID, dialogID: dialogID, peerID: dialogID,
                fromID: accountID, messageID: messageID, date: Int32(Date().timeIntervalSince1970),
                text: "", mediaPath: missingPath, mimeType: "image/jpeg", isDeleted: false
            )
            let saved = AyuGramMediaArchive.saveToSaved(message: message)
            let savedStem = "account-\\(accountID)-dialog-\\(dialogID)-message-\\(messageID)"
            let metadata = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
                .appendingPathComponent("Telegram", isDirectory: true)
                .appendingPathComponent("AyuGram", isDirectory: true)
                .appendingPathComponent("saved", isDirectory: true)
                .appendingPathComponent("Messages", isDirectory: true)
                .appendingPathComponent("\\(savedStem).json")
            let ok = !saved && !(metadata.map { FileManager.default.fileExists(atPath: $0.path) } ?? false)
            return (ok, ok ? "missing media did not create a false-positive Saved record" : "missing media was incorrectly reported as saved")
        }

        add("same-time media revisions remain distinct") {
            let dialogID = Int64(9_830_000) + abs(accountID % 100_000)
            let messageID = Int32(1_730_000_000) + abs(Int32(accountID % 10_000))
            let editDate = Int32(Date().timeIntervalSince1970)
            let firstPath = "/tmp/ayu-revision-first-\\(accountID).jpg"
            let secondPath = "/tmp/ayu-revision-second-\\(accountID).jpg"
            let first = AyuMessage(fakeID: 0, userID: accountID, dialogID: dialogID, peerID: dialogID, fromID: accountID, messageID: messageID, date: editDate, editDate: editDate, text: "", mediaPath: firstPath, mimeType: "image/jpeg", isDeleted: false)
            let second = AyuMessage(fakeID: 0, userID: accountID, dialogID: dialogID, peerID: dialogID, fromID: accountID, messageID: messageID, date: editDate, editDate: editDate, text: "", mediaPath: secondPath, mimeType: "image/jpeg", isDeleted: false)
            _ = AyuGramPostboxHistoryStore.appendEdited(transaction: transaction, messages: [first, second])
            let revisions = AyuGramPostboxHistoryStore.revisions(transaction: transaction, userID: accountID, dialogID: dialogID, messageID: messageID, limit: 10)
            let paths = Set(revisions.compactMap { $0.mediaPath })
            let ok = paths.contains(firstPath) && paths.contains(secondPath)
            return (ok, ok ? "same-time media-only revisions remain independently addressable" : "one same-time media revision was dropped")
        }
"""
if 'add("History → Saved rejects missing media")' not in smoke_text or 'add("same-time media revisions remain distinct")' not in smoke_text:
    smoke_text = smoke_text.replace('        add("history display labels") {', missing_media_test + '        add("history display labels") {', 1)
smoke.write_text(smoke_text, encoding="utf-8")


# Add a separate user-controlled Saved folder. History is automatic; Saved is
# populated only when the user taps the row's real Save action.
archive_text = archive.read_text()
save_anchor = '''    public static func archive(
'''
save_api = '''    public static func saveToSaved(message: AyuMessage) -> Bool {
        let root = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
            .appendingPathComponent("Telegram", isDirectory: true)
            .appendingPathComponent("AyuGram", isDirectory: true)
            .appendingPathComponent("saved", isDirectory: true)
        guard let root else { return false }

        let mediaRoot = root.appendingPathComponent("Media", isDirectory: true)
        let messagesRoot = root.appendingPathComponent("Messages", isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: mediaRoot, withIntermediateDirectories: true)
            try FileManager.default.createDirectory(at: messagesRoot, withIntermediateDirectories: true)
        } catch {
            return false
        }

        var didSave = false
        let filePrefix = "message-\\(message.messageID)"

        if let source = message.mediaPath, FileManager.default.fileExists(atPath: source) {
            let sourceURL = URL(fileURLWithPath: source)
            let sourceDirectory = sourceURL.deletingLastPathComponent()
            let resourceFiles = ((try? FileManager.default.contentsOfDirectory(
                at: sourceDirectory,
                includingPropertiesForKeys: [.isRegularFileKey],
                options: [.skipsHiddenFiles]
            )) ?? []).filter { url in
                url.pathExtension.lowercased() != "json" &&
                (try? url.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true
            }.sorted { $0.lastPathComponent.localizedStandardCompare($1.lastPathComponent) == .orderedAscending }

            if resourceFiles.count > 1 {
                for (index, file) in resourceFiles.enumerated() {
                    let ext = file.pathExtension.isEmpty ? (pathExtension(for: message.mimeType) ?? "bin") : file.pathExtension
                    let destination = mediaRoot.appendingPathComponent("\\(filePrefix)-media-\\(index + 1).\\(ext)")
                    do {
                        if !FileManager.default.fileExists(atPath: destination.path) {
                            try FileManager.default.copyItem(at: file, to: destination)
                        }
                        didSave = true
                    } catch {
                        return false
                    }
                }
            } else {
                let ext = sourceURL.pathExtension.isEmpty ? (pathExtension(for: message.mimeType) ?? "bin") : sourceURL.pathExtension
                let destination = mediaRoot.appendingPathComponent("\\(filePrefix)-media.\\(ext)")
                do {
                    if !FileManager.default.fileExists(atPath: destination.path) {
                        try FileManager.default.copyItem(at: sourceURL, to: destination)
                    }
                    didSave = true
                } catch {
                    return false
                }
            }
        }

        if !message.text.isEmpty, let data = message.text.data(using: .utf8) {
            do {
                try data.write(to: messagesRoot.appendingPathComponent("\\(filePrefix).txt"), options: .atomic)
                didSave = true
            } catch {
                return false
            }
        }

        guard didSave else {
            return false
        }

        let metadata: [String: Any] = [
            "messageID": message.messageID,
            "dialogID": message.dialogID,
            "accountID": message.userID,
            "senderID": message.fromID,
            "date": message.date,
            "editDate": message.editDate,
            "mimeType": message.mimeType ?? "",
            "text": message.text,
            "isDeleted": message.isDeleted
        ]
        do {
            let data = try JSONSerialization.data(withJSONObject: metadata, options: [.prettyPrinted, .sortedKeys])
            try data.write(to: messagesRoot.appendingPathComponent("\\(filePrefix).json"), options: .atomic)
        } catch {
            return false
        }

        return true
    }

'''
if save_anchor not in archive_text:
    raise SystemExit("Saved API insertion anchor missing")
if "public static func saveToSaved(message: AyuMessage) -> Bool" not in archive_text:
    archive.write_text(archive_text.replace(save_anchor, save_api + save_anchor, 1))

# Apply the fail-closed content rule to the real archive implementation from the patch.
archive_text = archive.read_text(encoding="utf-8")
saved_start = archive_text.index("public static func saveToSaved")
saved_end = archive_text.index("public static func archive", saved_start)
saved_body = archive_text[saved_start:saved_end]
metadata_anchor = """        let metadata: [String: Any] = [
            "messageID": message.messageID,"""
metadata_guard = """        guard didSave else {
            return false
        }

        let metadata: [String: Any] = [
            "messageID": message.messageID,"""
if "guard didSave else" not in saved_body:
    if metadata_anchor not in saved_body:
        raise SystemExit("Saved content guard anchor missing from saveToSaved")
    saved_body = saved_body.replace(metadata_anchor, metadata_guard, 1)
# A metadata sidecar must never turn a failed media/text copy into a successful Save.
# Support both the legacy message-ID filename and the hardened account/dialog stem.
metadata_section = saved_body.split("let metadata: [String: Any]", 1)
if len(metadata_section) != 2:
    raise SystemExit("Saved metadata section is not unique")
metadata_body = metadata_section[1]
metadata_write = re.search(
    r'(?m)(^[ \t]*try data\.write\(to: messagesRoot\.appendingPathComponent\(".*?\.json"\), options: \.atomic\)\n)[ \t]*didSave = true\n',
    metadata_body,
)
if metadata_write:
    metadata_body = metadata_body[:metadata_write.start()] + metadata_write.group(1) + metadata_body[metadata_write.end():]
elif re.search(r'(?m)^[ \\t]*didSave = true[ \\t]*$', metadata_body):
    raise SystemExit("Unrecognized metadata-only Saved success flag")
saved_body = metadata_section[0] + "let metadata: [String: Any]" + metadata_body
archive_text = archive_text[:saved_start] + saved_body + archive_text[saved_end:]
archive.write_text(archive_text, encoding="utf-8")

# Turn each History row into a real actionable Save row while keeping the
# message preview/date/media information visible.
ui_text = ui.read_text()

history_preview_helper = '''private final class AyuHistoryDocumentPreviewer: NSObject, UIDocumentInteractionControllerDelegate {
    static let shared = AyuHistoryDocumentPreviewer()
    private var controller: UIDocumentInteractionController?
    private weak var presenter: UIViewController?

    func open(path: String) {
        guard FileManager.default.fileExists(atPath: path) else { return }
        let roots = UIApplication.shared.connectedScenes.compactMap { scene -> UIViewController? in
            guard let windowScene = scene as? UIWindowScene else { return nil }
            return windowScene.windows.first(where: { $0.isKeyWindow })?.rootViewController
        }
        guard var presenter = roots.first else { return }
        while let next = presenter.presentedViewController { presenter = next }
        self.presenter = presenter
        let controller = UIDocumentInteractionController(url: URL(fileURLWithPath: path))
        controller.delegate = self
        self.controller = controller
        _ = controller.presentPreview(animated: true)
    }

    func documentInteractionControllerViewControllerForPreview(_ controller: UIDocumentInteractionController) -> UIViewController {
        return presenter ?? UIViewController()
    }
}

private final class AyuHistoryBubbleItem: ListViewItem {
    let presentationData: ItemListPresentationData
    let message: AyuMessage
    let displayText: String
    let displayDate: String
    let displayKind: String

    init(presentationData: ItemListPresentationData, message: AyuMessage, displayText: String, displayDate: String, displayKind: String) {
        self.presentationData = presentationData
        self.message = message
        self.displayText = displayText
        self.displayDate = displayDate
        self.displayKind = displayKind
    }

    var approximateHeight: CGFloat {
        return self.message.mediaPath == nil ? 92.0 : 230.0
    }

    func nodeConfiguredForParams(
        async: @escaping (@escaping () -> Void) -> Void,
        params: ListViewItemLayoutParams,
        synchronousLoads: Bool,
        previousItem: ListViewItem?,
        nextItem: ListViewItem?,
        completion: @escaping (ListViewItemNode, @escaping () -> (Signal<Void, NoError>?, (ListViewItemApply) -> Void)) -> Void
    ) {
        async {
            let node = AyuHistoryBubbleItemNode()
            let (layout, apply) = node.asyncLayout()(self, params)
            node.contentSize = layout.contentSize
            node.insets = layout.insets
            Queue.mainQueue().async {
                completion(node, {
                    return (nil, { _ in apply() })
                })
            }
        }
    }

    func updateNode(
        async: @escaping (@escaping () -> Void) -> Void,
        node: @escaping () -> ListViewItemNode,
        params: ListViewItemLayoutParams,
        previousItem: ListViewItem?,
        nextItem: ListViewItem?,
        animation: ListViewItemUpdateAnimation,
        completion: @escaping (ListViewItemNodeLayout, @escaping (ListViewItemApply) -> Void) -> Void
    ) {
        async {
            guard let node = node() as? AyuHistoryBubbleItemNode else {
                return
            }
            let (layout, apply) = node.asyncLayout()(self, params)
            Queue.mainQueue().async {
                completion(layout, { _ in apply() })
            }
        }
    }
}

private final class AyuHistoryBubbleItemNode: ListViewItemNode {
    private let bubbleView = UIView()
    private let senderLabel = UILabel()
    private let bodyLabel = UILabel()
    private let kindLabel = UILabel()
    private let timeLabel = UILabel()
    private let mediaView = UIImageView()
    private let mediaTitleLabel = UILabel()
    private let saveButton = UIButton(type: .system)
    private let mediaButton = UIButton(type: .system)
    private var item: AyuHistoryBubbleItem?
    private var activeMediaThumbnailGenerator: AVAssetImageGenerator?

    override init(layerBacked: Bool = false, rotated: Bool = false, seeThrough: Bool = false) {
        super.init(layerBacked: layerBacked, rotated: rotated, seeThrough: seeThrough)
        self.bubbleView.layer.cornerRadius = 17.0
        self.bubbleView.layer.masksToBounds = true
        self.senderLabel.font = UIFont.systemFont(ofSize: 14.0, weight: .semibold)
        self.kindLabel.font = UIFont.systemFont(ofSize: 12.0, weight: .medium)
        self.bodyLabel.font = UIFont.systemFont(ofSize: 16.0)
        self.bodyLabel.numberOfLines = 0
        self.timeLabel.font = UIFont.systemFont(ofSize: 11.0)
        self.timeLabel.textAlignment = .left
        self.mediaView.layer.cornerRadius = 12.0
        self.mediaView.layer.masksToBounds = true
        self.mediaView.contentMode = .scaleAspectFill
        self.mediaTitleLabel.font = UIFont.systemFont(ofSize: 14.0, weight: .semibold)
        self.mediaTitleLabel.numberOfLines = 2
        self.mediaTitleLabel.textAlignment = .center
        self.saveButton.setTitle("💾", for: .normal)
        self.saveButton.titleLabel?.font = UIFont.systemFont(ofSize: 17.0)
        self.saveButton.accessibilityLabel = "Save to Saved"
        self.mediaButton.accessibilityLabel = "Open media"

        self.view.addSubview(self.bubbleView)
        self.bubbleView.addSubview(self.senderLabel)
        self.bubbleView.addSubview(self.kindLabel)
        self.bubbleView.addSubview(self.bodyLabel)
        self.bubbleView.addSubview(self.mediaView)
        self.bubbleView.addSubview(self.mediaTitleLabel)
        self.bubbleView.addSubview(self.timeLabel)
        self.bubbleView.addSubview(self.saveButton)
        self.bubbleView.addSubview(self.mediaButton)

        self.saveButton.addTarget(self, action: #selector(self.savePressed), for: .touchUpInside)
        self.mediaButton.addTarget(self, action: #selector(self.mediaPressed), for: .touchUpInside)
    }

    func asyncLayout() -> (_ item: AyuHistoryBubbleItem, _ params: ListViewItemLayoutParams) -> (ListViewItemNodeLayout, () -> Void) {
        return { [weak self] item, params in
            guard let self else {
                return (ListViewItemNodeLayout(contentSize: CGSize(width: params.width, height: 1.0), insets: UIEdgeInsets()), {})
            }
            let bubbleWidth = min(max(params.width * 0.80, 220.0), min(params.width - 24.0, 340.0))
            let outgoing = item.message.fromID == item.message.userID
            let textWidth = bubbleWidth - 28.0
            let bodyRect = (item.displayText as NSString).boundingRect(
                with: CGSize(width: textWidth, height: CGFloat.greatestFiniteMagnitude),
                options: [.usesLineFragmentOrigin, .usesFontLeading],
                attributes: [.font: UIFont.systemFont(ofSize: 16.0)],
                context: nil
            )
            let hasMedia = AyuGramMediaArchive.isArchivedFile(item.message.mediaPath)
            let bodyHeight = item.displayText.isEmpty && hasMedia ? 0.0 : max(20.0, ceil(bodyRect.height))
            let mediaHeight: CGFloat = hasMedia ? 165.0 : 0.0
            let mediaGap: CGFloat = hasMedia ? 10.0 : 0.0
            let contentHeight = 12.0 + 18.0 + 4.0 + 16.0 + 8.0 + bodyHeight + mediaGap + mediaHeight + 6.0 + 24.0 + 8.0
            let layout = ListViewItemNodeLayout(
                contentSize: CGSize(width: params.width, height: contentHeight),
                insets: UIEdgeInsets(top: 4.0, left: 0.0, bottom: 4.0, right: 0.0)
            )
            return (layout, {
                self.item = item
                self.view.backgroundColor = UIColor { trait in
                    if trait.userInterfaceStyle == .dark {
                        return UIColor(red: 0.07, green: 0.08, blue: 0.09, alpha: 1.0)
                    }
                    return UIColor(red: 0.92, green: 0.94, blue: 0.96, alpha: 1.0)
                }
                self.bubbleView.backgroundColor = UIColor { trait in
                    if outgoing {
                        if trait.userInterfaceStyle == .dark {
                            return UIColor(red: 0.13, green: 0.25, blue: 0.34, alpha: 1.0)
                        }
                        return UIColor(red: 0.84, green: 0.93, blue: 1.0, alpha: 1.0)
                    }
                    if trait.userInterfaceStyle == .dark {
                        return UIColor(red: 0.14, green: 0.16, blue: 0.18, alpha: 1.0)
                    }
                    return UIColor.white
                }
                self.senderLabel.textColor = UIColor { trait in
                    if trait.userInterfaceStyle == .dark {
                        return UIColor(red: 0.48, green: 0.72, blue: 0.98, alpha: 1.0)
                    }
                    return UIColor(red: 0.10, green: 0.42, blue: 0.73, alpha: 1.0)
                }
                self.kindLabel.textColor = item.message.isDeleted ? UIColor.systemRed : UIColor.systemOrange
                self.bodyLabel.textColor = UIColor.label
                self.timeLabel.textColor = UIColor.secondaryLabel
                self.senderLabel.text = item.senderName.isEmpty ? "Unknown sender" : item.senderName
                self.kindLabel.text = item.displayKind
                self.bodyLabel.text = item.displayText
                self.timeLabel.text = item.displayDate

                let bubbleX = outgoing ? max(12.0, params.width - bubbleWidth - 12.0) : 12.0
                self.bubbleView.frame = CGRect(x: bubbleX, y: 4.0, width: bubbleWidth, height: contentHeight - 8.0)
                self.senderLabel.frame = CGRect(x: 14.0, y: 9.0, width: bubbleWidth - 64.0, height: 18.0)
                self.kindLabel.frame = CGRect(x: 14.0, y: 29.0, width: bubbleWidth - 28.0, height: 16.0)
                self.bodyLabel.frame = CGRect(x: 14.0, y: 49.0, width: textWidth, height: bodyHeight)

                if hasMedia, let path = item.message.mediaPath {
                    self.mediaView.isHidden = false
                    self.mediaButton.isHidden = false
                    self.mediaTitleLabel.isHidden = false
                    self.layoutMedia(path: path, frame: CGRect(x: 14.0, y: 49.0 + bodyHeight + 10.0, width: bubbleWidth - 28.0, height: mediaHeight))
                } else {
                    self.mediaView.isHidden = true
                    self.mediaButton.isHidden = true
                    self.mediaTitleLabel.isHidden = true
                }

                let footerY = hasMedia ? 49.0 + bodyHeight + 10.0 + mediaHeight + 6.0 : 49.0 + bodyHeight + 6.0
                self.timeLabel.frame = CGRect(x: 14.0, y: footerY, width: bubbleWidth - 62.0, height: 20.0)
                self.saveButton.frame = CGRect(x: bubbleWidth - 38.0, y: footerY - 5.0, width: 30.0, height: 30.0)
            })
        }
    }

    private func layoutMedia(path: String, frame: CGRect) {
        self.mediaView.frame = frame
        self.mediaButton.frame = frame
        self.mediaTitleLabel.frame = frame.insetBy(dx: 18.0, dy: 50.0)

        self.activeMediaThumbnailGenerator?.cancelAllCGImageGeneration()
        self.activeMediaThumbnailGenerator = nil

        let ext = URL(fileURLWithPath: path).pathExtension.lowercased()
        let mime = self.item?.message.mimeType?.lowercased() ?? ""
        let isImage = mime.hasPrefix("image/") || ["jpg", "jpeg", "png", "webp", "gif", "heic"].contains(ext)
        let isVideo = mime.hasPrefix("video/") || ["mp4", "mov", "m4v"].contains(ext)

        if isImage, let image = UIImage(contentsOfFile: path) {
            self.mediaView.image = image
            self.mediaView.contentMode = .scaleAspectFill
            self.mediaView.backgroundColor = .clear
            self.mediaTitleLabel.text = nil
        } else if isVideo {
            self.mediaView.image = UIImage(systemName: "play.circle.fill")
            self.mediaView.backgroundColor = UIColor.tertiarySystemBackground
            self.mediaView.tintColor = UIColor.secondaryLabel
            self.mediaView.contentMode = .center
            self.mediaTitleLabel.text = URL(fileURLWithPath: path).lastPathComponent
            self.mediaTitleLabel.textColor = UIColor.label

            let asset = AVURLAsset(url: URL(fileURLWithPath: path))
            let generator = AVAssetImageGenerator(asset: asset)
            generator.appliesPreferredTrackTransform = true
            generator.maximumSize = CGSize(width: 640.0, height: 480.0)
            self.activeMediaThumbnailGenerator = generator
            let requestTime = NSValue(time: CMTime(seconds: 0.1, preferredTimescale: 600))
            generator.generateCGImagesAsynchronously(forTimes: [requestTime]) { [weak self] _, image, _, _, _ in
                guard let image else {
                    return
                }
                DispatchQueue.main.async {
                    guard let self, self.item?.message.mediaPath == path else {
                        return
                    }
                    self.mediaView.image = UIImage(cgImage: image)
                    self.mediaView.contentMode = .scaleAspectFill
                    self.mediaView.backgroundColor = .clear
                    self.mediaTitleLabel.text = nil
                }
            }
        } else {
            if mime.hasPrefix("audio/") || ["mp3", "m4a", "aac", "ogg", "wav"].contains(ext) {
                self.mediaView.image = UIImage(systemName: "waveform.circle.fill")
            } else {
                self.mediaView.image = UIImage(systemName: "doc.circle.fill")
            }
            self.mediaView.backgroundColor = UIColor.tertiarySystemBackground
            self.mediaView.tintColor = UIColor.secondaryLabel
            self.mediaView.contentMode = .center
            self.mediaTitleLabel.text = URL(fileURLWithPath: path).lastPathComponent
            self.mediaTitleLabel.textColor = UIColor.label
        }
    }

    @objc private func savePressed() {
        guard let item else { return }
        if AyuGramMediaArchive.saveToSaved(message: item.message) {
            self.saveButton.setTitle("✓", for: .normal)
        }
    }

    @objc private func mediaPressed() {
        guard let path = self.item?.message.mediaPath else { return }
        AyuHistoryDocumentPreviewer.shared.open(path: path)
    }
}

private enum AyuHistoryEntry: ItemListNodeEntry {
    case header(String)
    case message(Int64, AyuMessage, String, String, String)
    case empty(String)

    var section: ItemListSectionId { return 0 }

    var stableId: Int64 {
        switch self {
        case .header:
            return 0
        case let .message(id, _, _, _, _):
            return 1_000_000_000 + id * 10
        case .empty:
            return 1
        }
    }

    static func == (lhs: AyuHistoryEntry, rhs: AyuHistoryEntry) -> Bool {
        switch (lhs, rhs) {
        case let (.header(a), .header(b)):
            return a == b
        case let (.message(aId, _, aText, aDate, aKind), .message(bId, _, bText, bDate, bKind)):
            return aId == bId && aText == bText && aDate == bDate && aKind == bKind
        case let (.empty(a), .empty(b)):
            return a == b
        default:
            return false
        }
    }

    static func < (lhs: AyuHistoryEntry, rhs: AyuHistoryEntry) -> Bool {
        return lhs.stableId < rhs.stableId
    }

    func item(presentationData: ItemListPresentationData, arguments: Any) -> ListViewItem {
        switch self {
        case let .header(text):
            return ItemListSectionHeaderItem(presentationData: presentationData, text: text, sectionId: self.section)
        case let .message(_, message, body, date, kind):
            return AyuHistoryBubbleItem(
                presentationData: presentationData,
                message: message,
                displayText: body,
                displayDate: date,
                displayKind: kind
            )
        case let .empty(text):
            return ItemListTextItem(presentationData: presentationData, text: .plain(text), sectionId: self.section)
        }
    }
}
'''

# Replace the entire History item model with the Telegram-style message-bubble UI.
# Do this unconditionally: a stale class/comment name must not skip installing the layout.
history_enum_marker = "private enum AyuHistoryEntry: ItemListNodeEntry {"
enum_start = ui_text.find(history_enum_marker)
arguments_marker = "private final class AyuSettingsArguments {"
arguments_start = ui_text.find(arguments_marker, enum_start)
if enum_start < 0 or arguments_start < 0:
    raise SystemExit("Could not locate History entries and AyuSettingsArguments anchors")
template_enum_start = history_preview_helper.find(history_enum_marker)
if template_enum_start < 0 or "AyuHistoryBubbleItemNode" not in history_preview_helper:
    raise SystemExit("Telegram-style History bubble template is incomplete")
ui_text = ui_text[:enum_start] + history_preview_helper + "\n\n" + ui_text[arguments_start:]
ui.write_text(ui_text)

if "AyuHistoryBubbleItemNode" not in ui_text or "savePressed" not in ui_text or "mediaPressed" not in ui_text:
    raise SystemExit("Telegram-style History bubble UI was not installed")

# Validate the user-visible Save action and its real storage contract.
archive_text = archive.read_text()
ui_text = ui.read_text()
if "public static func saveToSaved(message: AyuMessage) -> Bool" not in archive_text:
    raise SystemExit("Saved action implementation missing")
if "AyuGramMediaArchive.saveToSaved(message: message)" not in ui_text and "AyuGramMediaArchive.saveToSaved(message: item.message)" not in ui_text:
    raise SystemExit("History Save action wiring missing")
if '.appendingPathComponent("saved", isDirectory: true)' not in archive_text:
    raise SystemExit("saved folder path missing")

# Add a runtime smoke test proving a media copy really reaches the Saved folder.
smoke_text = smoke.read_text()
anchor = '        add("history display labels") {'
if anchor not in smoke_text:
    raise SystemExit("Smoke test saved-copy anchor missing")
if 'add("History → Saved copy")' not in smoke_text:
    smoke.write_text(smoke_text.replace(anchor, test + anchor, 1))


# AyuGram History v4 requirements: sender names + deletion timestamps + peer-info More menu.
# These changes are applied after the main patch so the final Telegram-iOS tree,
# simulator smoke test, and AltStore IPA all receive the same behavior.

# 1) Durable history metadata: sender name + exact local deletion time.
message_text = message.read_text()
if "public let fromName: String?" not in message_text:
    anchor = "    public let fromID: Int64\n"
    if anchor not in message_text:
        raise SystemExit("AyuMessage fromID anchor not found")
    message_text = message_text.replace(anchor, anchor + "    public let fromName: String?\n", 1)

if "public let deletedAt: Int32?" not in message_text:
    anchor = "    public let isDeleted: Bool\n"
    if anchor not in message_text:
        raise SystemExit("AyuMessage isDeleted anchor not found")
    message_text = message_text.replace(anchor, anchor + "    public let deletedAt: Int32?\n", 1)

if "        fromName: String? = nil," not in message_text:
    anchor = "        fromID: Int64,\n"
    if anchor not in message_text:
        raise SystemExit("AyuMessage init fromID anchor not found")
    message_text = message_text.replace(anchor, anchor + "        fromName: String? = nil,\n", 1)

if "        deletedAt: Int32? = nil\n" not in message_text:
    anchor = "        isDeleted: Bool\n"
    if anchor not in message_text:
        raise SystemExit("AyuMessage init isDeleted anchor not found")
    message_text = message_text.replace(anchor, "        isDeleted: Bool,\n        deletedAt: Int32? = nil\n", 1)

if "        self.fromName = fromName\n" not in message_text:
    anchor = "        self.fromID = fromID\n"
    if anchor not in message_text:
        raise SystemExit("AyuMessage self.fromID anchor not found")
    message_text = message_text.replace(anchor, anchor + "        self.fromName = fromName\n", 1)

if "        self.deletedAt = deletedAt\n" not in message_text:
    anchor = "        self.isDeleted = isDeleted\n"
    if anchor not in message_text:
        raise SystemExit("AyuMessage self.isDeleted anchor not found")
    message_text = message_text.replace(anchor, anchor + "        self.deletedAt = deletedAt\n", 1)

# Keep metadata when the Postbox history store creates its durable copy.
message_text = message_text.replace(
    "            fromID: message.fromID,\n",
    "            fromID: message.fromID,\n            fromName: message.fromName,\n",
)
message_text = message_text.replace(
    "                fromID: snapshot.fromID,\n",
    "                fromID: snapshot.fromID,\n                fromName: snapshot.fromName,\n",
)
message_text = message_text.replace(
    "            isDeleted: deleted\n",
    "            isDeleted: deleted,\n            deletedAt: message.deletedAt\n",
)
message_text = message_text.replace(
    "                isDeleted: snapshot.isDeleted\n",
    "                isDeleted: snapshot.isDeleted,\n                deletedAt: snapshot.deletedAt\n",
)
message.write_text(message_text)

# 2) Snapshot bridge: automatically timestamp deletion events and retain sender name.
bridge_text = (root / "submodules/AyuGramIOS/Sources/AyuGramPostboxBridge.swift").read_text()
if "fromName: String? = nil" not in bridge_text:
    anchor = "        accountID: Int64,\n"
    if anchor not in bridge_text:
        raise SystemExit("Bridge accountID anchor not found")
    bridge_text = bridge_text.replace(anchor, anchor + "        fromName: String? = nil,\n", 1)
bridge_text = bridge_text.replace(
    "            fromID: authorID,\n",
    "            fromID: authorID,\n            fromName: fromName,\n",
)
bridge_text = bridge_text.replace(
    "            isDeleted: isDeleted\n",
    "            isDeleted: isDeleted,\n            deletedAt: isDeleted ? Int32(Date().timeIntervalSince1970) : nil\n",
)
(root / "submodules/AyuGramIOS/Sources/AyuGramPostboxBridge.swift").write_text(bridge_text)

# 3) Deleted-message capture receives an explicit sender-name lookup from TelegramCore.
capture_text = capture.read_text()
if "senderNames: [Int32: String] = [:]" not in capture_text:
    anchor = "        accountID: Int64\n"
    if anchor not in capture_text:
        raise SystemExit("Capture accountID anchor not found")
    capture_text = capture_text.replace(anchor, "        accountID: Int64,\n        senderNames: [Int32: String] = [:]\n", 1)
capture_text = capture_text.replace(
    "                accountID: accountID,\n                isDeleted: true,",
    "                accountID: accountID,\n                fromName: senderNames[message.id.id],\n                isDeleted: true,",
)
# Preserve sender/deletion metadata in the manual Saved copy.
capture_text = capture_text.replace(
    "            fromID: snapshot.fromID,\n",
    "            fromID: snapshot.fromID,\n            fromName: snapshot.fromName,\n",
)
capture_text = capture_text.replace(
    "            isDeleted: snapshot.isDeleted\n",
    "            isDeleted: snapshot.isDeleted,\n            deletedAt: snapshot.deletedAt\n",
)
capture.write_text(capture_text)

# 4) TelegramCore deletion path: resolve the author's display name before the
# message is removed. This does not bypass Telegram transport/security rules.
delete_paths = [
    root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessages.swift",
    root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift",
]
# Automatic History media: capture one largest photo representation per image,
# while retaining videos/files as individual resources. This avoids storing
# thumbnails and alternate photo sizes redundantly.
automatic_media_old = "                if let image = media as? TelegramMediaImage {\n                    for representation in image.representations.sorted(by: {\n                        Int64($0.dimensions.width) * Int64($0.dimensions.height)\n                            > Int64($1.dimensions.width) * Int64($1.dimensions.height)\n                    }) {\n                        resources.append(AyuMediaResourceInfo(id: representation.resource.id.stringRepresentation, mimeType: \"image/jpeg\"))\n                    }\n                } else if let file = media as? TelegramMediaFile {\n                    resources.append(AyuMediaResourceInfo(id: file.resource.id.stringRepresentation, mimeType: file.mimeType))\n                }"
automatic_media_new = "                if let image = media as? TelegramMediaImage,\n                   let representation = image.representations.max(by: {\n                       Int64($0.dimensions.width) * Int64($0.dimensions.height)\n                           < Int64($1.dimensions.width) * Int64($1.dimensions.height)\n                   }) {\n                    resources.append(AyuMediaResourceInfo(id: representation.resource.id.stringRepresentation, mimeType: \"image/jpeg\"))\n                } else if let file = media as? TelegramMediaFile {\n                    resources.append(AyuMediaResourceInfo(id: file.resource.id.stringRepresentation, mimeType: file.mimeType))\n                }"

# Exact indentation used by the edit-history hook.
automatic_media_old_edited = "                            if let image = media as? TelegramMediaImage {\n                                for representation in image.representations.sorted(by: {\n                                    Int64($0.dimensions.width) * Int64($0.dimensions.height)\n                                        > Int64($1.dimensions.width) * Int64($1.dimensions.height)\n                                }) {\n                                    resources.append(AyuMediaResourceInfo(id: representation.resource.id.stringRepresentation, mimeType: \"image/jpeg\"))\n                                }\n                            } else if let file = media as? TelegramMediaFile {\n                                resources.append(AyuMediaResourceInfo(id: file.resource.id.stringRepresentation, mimeType: file.mimeType))\n                            }"
automatic_media_new_edited = "                            if let image = media as? TelegramMediaImage,\n                               let representation = image.representations.max(by: {\n                                   Int64($0.dimensions.width) * Int64($0.dimensions.height)\n                                       < Int64($1.dimensions.width) * Int64($1.dimensions.height)\n                               }) {\n                                resources.append(AyuMediaResourceInfo(id: representation.resource.id.stringRepresentation, mimeType: \"image/jpeg\"))\n                            } else if let file = media as? TelegramMediaFile {\n                                resources.append(AyuMediaResourceInfo(id: file.resource.id.stringRepresentation, mimeType: file.mimeType))\n                            }"
for delete_file in delete_paths:
    if not delete_file.exists():
        continue
    d = delete_file.read_text()

    if delete_file.name == "DeleteMessages.swift" and "var ayuSenderNames: [Int32: String] = [:]" not in d:
        # Capture is extracted into a reusable helper above. Its function-body
        # indentation is four spaces (the pre-extraction block used eight).
        anchor = "    let messages = ids.compactMap { transaction.getMessage($0) }\n"
        if anchor in d:
            insertion = '''    let resolvedMessages = ids.compactMap { transaction.getMessage($0) }
    let messages = resolvedMessages.filter { !$0.containsSecretMedia }
    var ayuSenderNames: [Int32: String] = [:]
    for message in messages {
        if let author = message.author {
            let name: String?
            if let user = author as? TelegramUser {
                let parts = [user.firstName, user.lastName].compactMap { $0 }.filter { !$0.isEmpty }
                name = parts.isEmpty ? nil : parts.joined(separator: " ")
            } else if let channel = author as? TelegramChannel {
                name = channel.title
            } else if let group = author as? TelegramGroup {
                name = group.title
            } else {
                name = nil
            }
            if let name, !name.isEmpty {
                ayuSenderNames[message.id.id] = name
            }
        }
    }
'''
            d = d.replace(anchor, insertion, 1)
        elif "var ayuSenderNames: [Int32: String] = [:]" not in d:
            raise SystemExit("DeleteMessages message snapshot anchor not found")
        d = d.replace(
            "        accountID: ayuAccountID\n    )",
            "        accountID: ayuAccountID,\n        senderNames: ayuSenderNames\n    )",
            1,
        )
    elif delete_file.name == "AccountStateManagementUtils.swift":
        # Interactive/automatic deletion ultimately flows through DeleteMessages,
        # so no duplicate sender-name logic is needed here.
        if automatic_media_old_edited in d:
            d = d.replace(automatic_media_old_edited, automatic_media_new_edited, 1)
        elif automatic_media_old in d:
            d = d.replace(automatic_media_old, automatic_media_new, 1)
        elif "AyuMediaResourceInfo" in d and "TelegramMediaImage" in d and "TelegramMediaFile" in d and "for representation in image.representations.sorted" in d:
            raise SystemExit(f"Automatic History photo capture anchor missing in {delete_file}")
        delete_file.write_text(d)

    if delete_file.name == "DeleteMessages.swift":
        # Remove Telegram's copyProtected flag only from deleted-message media
        # archival. The separate Before/original-edit path is in another file.
        old_deleted_media_gate = "guard !message.isCopyProtected(), !message.containsSecretMedia else {"
        new_deleted_media_gate = "guard !message.containsSecretMedia else {"
        if old_deleted_media_gate in d:
            if d.count(old_deleted_media_gate) != 1:
                raise SystemExit("Expected one direct deleted-message media protection gate")
            d = d.replace(old_deleted_media_gate, new_deleted_media_gate, 1)
        elif new_deleted_media_gate not in d:
            raise SystemExit("Direct deleted-message media capture gate was not found")
        direct_delete_capture = d.split("if let ayuAccountID", 1)[1].split("var resourceIds", 1)[0]
        if "isCopyProtected()" in direct_delete_capture:
            raise SystemExit("Direct deleted-message capture still uses copyProtected")
        delete_file.write_text(d)

# Re-check the extracted production capture helper after all other source rewrites.
# The helper is the boundary that builds the complete History snapshot, so protected
# messages must be filtered here (not merely omitted from mediaCaptures).
delete_source_text = delete_source.read_text(encoding="utf-8")
helper_signature = "public func _internal_captureDeletedMessages("
helper_start = delete_source_text.find(helper_signature)
if helper_start < 0:
    raise SystemExit("Deleted-message capture helper missing after extraction")
helper_brace = delete_source_text.find("{", helper_start)
if helper_brace < 0:
    raise SystemExit("Deleted-message capture helper opening brace missing")
helper_end = matching_delimiter(delete_source_text, helper_brace, "{", "}") + 1
helper_text = delete_source_text[helper_start:helper_end]
history_filter = "let messages = resolvedMessages.filter { !$0.containsSecretMedia }"
old_protected_filter = "let messages = resolvedMessages.filter { !$0.isCopyProtected() && !$0.containsSecretMedia }"
resolved_lookup = "let resolvedMessages = ids.compactMap { transaction.getMessage($0) }"
old_lookup = "let messages = ids.compactMap { transaction.getMessage($0) }"
protected_declaration = "let protectedMessages = resolvedMessages.filter { $0.isCopyProtected() || $0.containsSecretMedia }"

if protected_declaration in helper_text:
    protected_start = helper_text.index(protected_declaration)
    filter_start = helper_text.find(old_protected_filter, protected_start)
    if filter_start < 0:
        raise SystemExit("Old protected capture block is incomplete")
    line_start = helper_text.rfind("\n", 0, protected_start) + 1
    filter_line_end = helper_text.find("\n", filter_start)
    if filter_line_end < 0:
        filter_line_end = len(helper_text)
    else:
        filter_line_end += 1
    indent = helper_text[line_start:protected_start]
    helper_text = helper_text[:line_start] + indent + history_filter + "\n" + helper_text[filter_line_end:]
elif old_protected_filter in helper_text:
    helper_text = helper_text.replace(old_protected_filter, history_filter, 1)
elif history_filter not in helper_text:
    if old_lookup in helper_text:
        lookup_start = helper_text.index(old_lookup)
        line_start = helper_text.rfind("\n", 0, lookup_start) + 1
        indent = helper_text[line_start:lookup_start]
        helper_text = helper_text.replace(
            old_lookup,
            indent + resolved_lookup + "\n" + indent + history_filter,
            1
        )
    elif resolved_lookup in helper_text:
        lookup_start = helper_text.index(resolved_lookup)
        line_start = helper_text.rfind("\n", 0, lookup_start) + 1
        indent = helper_text[line_start:lookup_start]
        helper_text = helper_text.replace(
            resolved_lookup,
            resolved_lookup + "\n" + indent + history_filter,
            1
        )
    else:
        raise SystemExit("Capture helper has no safe message lookup anchor")

if "isCopyProtected()" in helper_text or history_filter not in helper_text:
    raise SystemExit("Deleted-message History helper still filters through copyProtected")
delete_source_text = delete_source_text[:helper_start] + helper_text + delete_source_text[helper_end:]
delete_source.write_text(delete_source_text, encoding="utf-8")
print("Verified deleted-message History capture includes group/channel/private messages except secret media.")

# Preserve the sender of the pre-edit snapshot as well as deleted-message snapshots.
capture_text = capture.read_text(encoding="utf-8")
edited_signature = """        mediaCapture: AyuMessageMediaCapture?,
        accountID: Int64,
        editDate: Int32
"""
edited_signature_new = """        mediaCapture: AyuMessageMediaCapture?,
        accountID: Int64,
        senderName: String? = nil,
        editDate: Int32
"""
if edited_signature_new not in capture_text:
    if capture_text.count(edited_signature) != 1:
        raise SystemExit("Edited capture sender-name signature anchor not unique")
    capture_text = capture_text.replace(edited_signature, edited_signature_new, 1)

edit_start = capture_text.index("public static func captureEdited")
edit_block = capture_text[edit_start:]
old_bridge = """            accountID: accountID,
            isDeleted: false,
            editDate: editDate,"""
new_bridge = """            accountID: accountID,
            fromName: senderName,
            isDeleted: false,
            editDate: editDate,"""
if new_bridge not in edit_block:
    if edit_block.count(old_bridge) != 1:
        raise SystemExit("Edited snapshot sender-name bridge anchor not unique")
    edit_block = edit_block.replace(old_bridge, new_bridge, 1)
capture_text = capture_text[:edit_start] + edit_block
capture.write_text(capture_text, encoding="utf-8")

# Resolve the old message's author before Telegram overwrites the Postbox row.
state_utils = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
state_text = state_utils.read_text(encoding="utf-8")
old_edit_call = """                        accountID: accountPeerId.toInt64(),
                        editDate: max(editedAttribute.date, previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0)"""
new_edit_call = """                        accountID: accountPeerId.toInt64(),
                        senderName: {
                            guard let author = previousMessage.author else { return nil }
                            if let user = author as? TelegramUser {
                                let parts = [user.firstName, user.lastName].compactMap { $0 }.filter { !$0.isEmpty }
                                return parts.isEmpty ? nil : parts.joined(separator: " ")
                            } else if let channel = author as? TelegramChannel {
                                return channel.title
                            } else if let group = author as? TelegramGroup {
                                return group.title
                            }
                            return nil
                        }(),
                        editDate: max(editedAttribute.date, previousMessage.attributes.compactMap { ($0 as? EditedMessageAttribute)?.date }.max() ?? 0)"""
if new_edit_call not in state_text:
    if state_text.count(old_edit_call) != 1:
        raise SystemExit("Pre-edit sender lookup anchor not unique in AccountStateManagementUtils")
    state_text = state_text.replace(old_edit_call, new_edit_call, 1)
state_utils.write_text(state_text, encoding="utf-8")

# 5) Manual AyuGram Save: retain sender name and local media even when Telegram's
# own Save/Forward action is unavailable. It still depends on media being locally available.
context_menu = root / "submodules/TelegramUI/Sources/ChatInterfaceStateContextMenus.swift"
if not context_menu.exists():
    raise SystemExit(f"Missing chat context menu: {context_menu}")
cm = context_menu.read_text()
if "let ayuSenderName: String?" not in cm:
    # Support both the original single-message Save implementation and the
    # newer multi-message/grouped-media implementation.
    import re
    snapshot_pattern = re.compile(
        r'''(?ms)([ 	]+)let snapshot = AyuGramPostboxBridge\.snapshot\(\n'''
        r'''\1    message: message,\n'''
        r'''\1    accountID: context\.account\.peerId\.toInt64\(\),\n'''
        r'''(?:\1    fromName: [^\n]+,\n)?'''
        r'''\1    isDeleted: false\n'''
        r'''\1\)'''
    )
    match = snapshot_pattern.search(cm)
    if not match:
        # The multi-message version uses "item" instead of "message".
        snapshot_pattern = re.compile(
            r'''(?ms)([ 	]+)let snapshot = AyuGramPostboxBridge\.snapshot\(\n'''
            r'''\1    message: item,\n'''
            r'''\1    accountID: accountID,\n'''
            r'''(?:\1    fromName: [^\n]+,\n)?'''
            r'''\1    isDeleted: false\n'''
            r'''\1\)'''
        )
        match = snapshot_pattern.search(cm)

    if not match:
        raise SystemExit("Manual Save snapshot anchor not found in current TelegramUI implementation")

    indent = match.group(1)
    original_call = match.group(0)
    if "message: item" in original_call:
        replacement = f'''{indent}let ayuSenderName: String? = {{
{indent}    guard let author = item.author else {{
{indent}        return nil
{indent}    }}
{indent}    if let user = author as? TelegramUser {{
{indent}        let parts = [user.firstName, user.lastName].compactMap {{ $0 }}.filter {{ !$0.isEmpty }}
{indent}        return parts.isEmpty ? nil : parts.joined(separator: " ")
{indent}    }} else if let channel = author as? TelegramChannel {{
{indent}        return channel.title
{indent}    }} else if let group = author as? TelegramGroup {{
{indent}        return group.title
{indent}    }}
{indent}    return nil
{indent}}}()
{indent}let snapshot = AyuGramPostboxBridge.snapshot(
{indent}    message: item,
{indent}    accountID: accountID,
{indent}    fromName: ayuSenderName,
{indent}    isDeleted: false
{indent})'''
    else:
        replacement = f'''{indent}let ayuSenderName: String? = {{
{indent}    guard let author = message.author else {{
{indent}        return nil
{indent}    }}
{indent}    if let user = author as? TelegramUser {{
{indent}        let parts = [user.firstName, user.lastName].compactMap {{ $0 }}.filter {{ !$0.isEmpty }}
{indent}        return parts.isEmpty ? nil : parts.joined(separator: " ")
{indent}    }} else if let channel = author as? TelegramChannel {{
{indent}        return channel.title
{indent}    }} else if let group = author as? TelegramGroup {{
{indent}        return group.title
{indent}    }}
{indent}    return nil
{indent}}}()
{indent}let snapshot = AyuGramPostboxBridge.snapshot(
{indent}    message: message,
{indent}    accountID: context.account.peerId.toInt64(),
{indent}    fromName: ayuSenderName,
{indent}    isDeleted: false
{indent})'''
    cm = cm[:match.start()] + replacement + cm[match.end():]

# Remove the experimental transfer action; it was not one of the two requested
# features and can create a false-success UX for protected media.
if 'AyuGram Transfer to Saved Messages' in cm:
    cm = re.sub(
        r'\n\s*actions\.append\(\.action\(ContextMenuActionItem\(text: "AyuGram Transfer to Saved Messages".*?\n\s*\}\)\)\)\n',
        "\n",
        cm,
        flags=re.S,
        count=1,
    )
# The pinned Telegram-iOS baseline exposes accountPeer as an optional EnginePeer.
# Keep the optional-safe expression after the AyuGram patch.
# The baseline History action opens the global screen. Route it to the
# current dialog so the visible menu always shows the correct chat history.
cm = cm.replace(
    "ayuGramHistoryScreen(context: context)",
    "ayuGramHistoryScreen(context: context, dialogID: message.id.peerId.toInt64())"
)
if "ayuGramHistoryScreen(context: context, dialogID: message.id.peerId.toInt64())" not in cm:
    raise SystemExit("Per-dialog History routing could not be installed")

cm = cm.replace("let isPremium = accountPeer.isPremium", "let isPremium = accountPeer?.isPremium ?? false")
# TelegramUI exposes media resources as TelegramMediaResource, not the internal
# MediaResource protocol name used by the initial multi-photo implementation.
cm = cm.replace("[(MediaResource, AyuMediaResourceInfo, String?)]", "[(TelegramMediaResource, AyuMediaResourceInfo, String?)]")
cm = cm.replace("[(MediaResource, AyuMediaResourceInfo, String?)] =", "[(TelegramMediaResource, AyuMediaResourceInfo, String?)] =")
# Force optional tuple elements explicitly so Swift does not infer the image branch as non-optional String.
cm = cm.replace('                                    "jpg"\n                                )', '                                    "jpg" as String?\n                                )')
cm = cm.replace("file.mimeType), nil)]", "file.mimeType), nil as String?)]")
context_menu.write_text(cm)

# 6) Peer info → avatar/profile → three-dots ("More") menu now contains the
# requested AyuGram History entry for the current group/channel/dialog.
peer_menu = root / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoScreenDisplayMediaGalleryContextMenu.swift"
if not peer_menu.exists():
    raise SystemExit(f"Missing PeerInfo more-menu source: {peer_menu}")
pm = peer_menu.read_text()
if "import AyuGramSettingsScreen" not in pm:
    pm = pm.replace("import Foundation\n", "import Foundation\nimport AyuGramSettingsScreen\n", 1)

if "func addAyuGramHistoryAction" not in pm:
    anchor = "        let peerId = self.peerId\n"
    helper = '''        let peerId = self.peerId

        func addAyuGramHistoryAction(_ items: inout [ContextMenuItem]) {
            items.append(.action(ContextMenuActionItem(
                text: "AyuGram History",
                icon: { theme in
                    return generateTintedImage(
                        image: UIImage(bundleImageName: "Chat/Context Menu/Save"),
                        color: theme.contextMenu.primaryColor
                    )
                },
                action: { [weak self] _, action in
                    action(.default)
                    guard let self else {
                        return
                    }
                    let historyController = ayuGramHistoryScreen(context: self.context, dialogID: self.peerId.toInt64())
                    self.controller?.push(historyController)
                }
            )))
        }
'''
    if anchor not in pm:
        raise SystemExit("PeerInfo menu peerId anchor not found")
    pm = pm.replace(anchor, helper, 1)

# Insert into the actual profile/media More-menu by its unique controller assignment.
# This is deliberately anchored to mediaGalleryContextMenu rather than relying on
# the ordinal position of makeContextController() calls, which can change upstream.
history_call = "                addAyuGramHistoryAction(&items)\n\n"
if "addAyuGramHistoryAction(&items)" not in pm:
    marker = "                strongSelf.mediaGalleryContextMenu = contextController"
    if marker not in pm:
        raise SystemExit("PeerInfo media More-menu controller anchor not found")
    marker_pos = pm.find(marker)
    controller_pos = pm.rfind(
        "                let contextController = makeContextController(",
        0,
        marker_pos
    )
    if controller_pos < 0:
        raise SystemExit("PeerInfo media More-menu context controller declaration not found")
    pm = pm[:controller_pos] + history_call + pm[controller_pos:]

if "addAyuGramHistoryAction(&items)" not in pm:
    raise SystemExit("PeerInfo three-dots History action insertion failed")
peer_menu.write_text(pm)

# 6b) The profile/group header three-dots menu is implemented in
# PeerInfoScreenPerformButtonAction.swift (not the media-gallery helper above).
# Put History directly into the same `items` array used by the visible More
# popup shown from the header button. This is the menu used for groups/channels
# (Boost / Report / Clear Messages / Leave).
more_menu_marker='''submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoScreenPerformButtonAction.swift'''
more_menu = root / more_menu_marker
if not more_menu.exists():
    raise SystemExit(f"Missing PeerInfo header More-menu source: {more_menu}")
more_text = more_menu.read_text()

if "import AyuGramSettingsScreen" not in more_text:
    more_text = more_text.replace("import Foundation\n", "import Foundation\nimport AyuGramSettingsScreen\n", 1)

history_action = '''                items.append(.action(ContextMenuActionItem(
                    text: "AyuGram History",
                    icon: { theme in
                        return generateTintedImage(
                            image: UIImage(bundleImageName: "Chat/Context Menu/Save"),
                            color: theme.contextMenu.primaryColor
                        )
                    },
                    action: { [weak self] _, f in
                        f(.dismissWithoutContent)
                        guard let self else {
                            return
                        }
                        self.controller?.push(
                            ayuGramHistoryScreen(
                                context: self.context,
                                dialogID: self.peerId.toInt64()
                            )
                        )
                    }
                )))
'''

if 'text: "AyuGram History"' not in more_text:
    anchor = '''                var items: [ContextMenuItem] = []
                guard let strongSelf = self else {
                    return .single(items)
                }
'''
    if anchor not in more_text:
        raise SystemExit("Header More-menu items anchor not found")
    more_text = more_text.replace(anchor, anchor + "\n" + history_action, 1)

if more_text.count('text: "AyuGram History"') != 1:
    raise SystemExit("Header More-menu must contain exactly one AyuGram History action")

more_menu.write_text(more_text)

# 6c) Keep History group-scoped: its only entry point is the group/profile three-dot menu above.
# Do not add a confusing global History shortcut to Telegram More/Settings.

# 7) History bubble UI: show real sender names and both timestamps.

ui = root / "submodules/TelegramUI/Components/AyuGramSettingsScreen/Sources/AyuGramSettingsScreen.swift"
if not ui.exists():
    raise SystemExit(f"Missing AyuGram History UI source: {ui}")
u = ui.read_text()
# A previous run may have left the original text-only UI on disk even though the
# template exists in this script. Rebuild the actual screen source if so.
if "let bubbleWidth = " not in u or "AyuHistoryBubbleItemNode" not in u:
    history_enum_marker = "private enum AyuHistoryEntry: ItemListNodeEntry {"
    enum_start = u.find(history_enum_marker)
    arguments_marker = "private final class AyuSettingsArguments {"
    arguments_start = u.find(arguments_marker, enum_start)
    if enum_start < 0 or arguments_start < 0:
        raise SystemExit("Could not find actual History source range for chat UI insertion")
    if "let bubbleWidth = " not in history_preview_helper or "AyuHistoryBubbleItemNode" not in history_preview_helper:
        raise SystemExit("The Telegram chat bubble template is missing its layout node")
    u = u[:enum_start] + history_preview_helper + "\n\n" + u[arguments_start:]
    ui.write_text(u)

if "import AVFoundation" not in u:
    u = u.replace("import UIKit\n", "import UIKit\nimport AVFoundation\n", 1)

if "let senderName: String" not in u:
    u = u.replace(
        "    let displayKind: String\n\n    init(presentationData:",
        "    let displayKind: String\n    let senderName: String\n\n    init(presentationData:",
        1,
    )
    u = u.replace(
        "displayDate: String, displayKind: String) {",
        "displayDate: String, displayKind: String, senderName: String) {",
        1,
    )
    u = u.replace(
        "        self.displayKind = displayKind\n",
        "        self.displayKind = displayKind\n        self.senderName = senderName\n",
        1,
    )
u = u.replace(
    'self.senderLabel.text = "From \\(item.message.fromID)"',
    'self.senderLabel.text = item.senderName.isEmpty ? "From \\(item.message.fromID)" : item.senderName',
    1,
)

# Carry sender name inside the ItemList entry.
u = u.replace(
    "case message(Int64, AyuMessage, String, String, String)",
    "case message(Int64, AyuMessage, String, String, String, String)",
    1,
)
u = u.replace(
    "case let .message(id, _, _, _, _):",
    "case let .message(id, _, _, _, _, _):",
    1,
)
u = u.replace(
    "case let (.message(aId, _, aText, aDate, aKind), .message(bId, _, bText, bDate, bKind)):",
    "case let (.message(aId, _, aText, aDate, aKind, aSender), .message(bId, _, bText, bDate, bKind, bSender)):",
    1,
)
u = u.replace(
    "return aId == bId && aText == bText && aDate == bDate && aKind == bKind",
    "return aId == bId && aText == bText && aDate == bDate && aKind == bKind && aSender == bSender",
    1,
)
u = u.replace(
    "case let .message(_, message, body, date, kind):",
    "case let .message(_, message, body, date, kind, sender):",
    1,
)
u = u.replace(
    "                displayKind: kind\n            )",
    "                displayKind: kind,\n                senderName: sender\n            )",
    1,
)

# Display a dedicated deletion timestamp in the metadata line.
if "let deletionDate" not in u:
    anchor = '''        let kind = AyuHistoryDisplay.label(isDeleted: message.isDeleted, settings: settings)
        let date = formatter.string(from: Date(timeIntervalSince1970: TimeInterval(message.date)))
'''
    replacement = '''        let kind = AyuHistoryDisplay.label(isDeleted: message.isDeleted, settings: settings)
        let date = formatter.string(from: Date(timeIntervalSince1970: TimeInterval(message.date)))
        let deletionDate: String? = {
            guard let deletedAt = message.deletedAt else {
                return nil
            }
            return formatter.string(from: Date(timeIntervalSince1970: TimeInterval(deletedAt)))
        }()
'''
    if anchor in u:
        u = u.replace(anchor, replacement, 1)
    else:
        raise SystemExit("History date anchor not found")

u = u.replace(
    "let kind = AyuHistoryDisplay.label(isDeleted: message.isDeleted, settings: settings)",
    'let kind = message.isDeleted ? "Deleted message" : "Edited message"',
    1,
)
u = u.replace(
    'let kind = message.isDeleted ? "Deleted message" : "Edited message"',
    'let kind = message.isDeleted ? "Deleted message" : "Edited message"\n        let historyMark = AyuHistoryDisplay.mark(isDeleted: message.isDeleted, settings: settings)\n        let dateMark = historyMark.isEmpty ? kind : historyMark',
    1,
)
u = u.replace("formatter.dateStyle = .medium", "formatter.dateStyle = .short", 1)

# Media with a valid archived file gets a real image/video preview in the bubble,
# so don't also render the old literal "(media)" placeholder. Only show a fallback
# label if no actual local file survived capture.
old_media_body = r'''        let mediaLabel: String
        if message.mediaPath != nil {
            mediaLabel = " • Media saved"
        } else if let mimeType = message.mimeType, !mimeType.isEmpty {
            mediaLabel = " • \(mimeType)"
        } else {
            mediaLabel = ""
        }
        let body = message.text.isEmpty ? "(media)\(mediaLabel)" : "\(message.text)\(mediaLabel)"'''
new_media_body = r'''        let body: String
        if !message.text.isEmpty {
            body = message.text
        } else if let mediaPath = message.mediaPath, FileManager.default.fileExists(atPath: mediaPath) {
            body = ""
        } else if let mimeType = message.mimeType, !mimeType.isEmpty {
            body = "Media unavailable (\(mimeType))"
        } else {
            body = "No text preview available"
        }'''
if old_media_body in u:
    u = u.replace(old_media_body, new_media_body, 1)
elif 'body = "Media unavailable (' not in u:
    raise SystemExit("History media placeholder source did not match the expected pattern")


# The current History source uses .item(id, text), not a .message entry.
# Preserve that established ItemList model and enrich its displayed text.
item_match = re.search(r'(?m)^(\s*)entries\.append\(\.item\(message\.fakeID, (.+)\)\)', u)
if item_match:
    indent = item_match.group(1)
    sender = indent + 'let sender = message.fromName ?? ""\n'
    meta = indent + 'let meta = deletionDate.map { "\\(dateMark) \\(date) • Deleted \\($0)" } ?? "\\(dateMark) \\(date)"\n'
    if "case message(Int64, AyuMessage" in u:
        replacement = sender + meta + indent + 'entries.append(.message(message.fakeID, message, body, meta, kind, sender))'
    else:
        replacement = sender + meta + indent + 'entries.append(.item(message.fakeID, "\\(sender.isEmpty ? \"Unknown sender\" : sender) • \\(kind) • \\(meta)\\n\\(body)"))'
    u = u[:item_match.start()] + replacement + u[item_match.end():]
else:
    # Support a future richer .message model if the source is deliberately upgraded.
    entry_match = re.search(r'(?m)^(\s*)entries\.append\(\.message\(message\.fakeID, message, body, date, kind\)\)', u)
    if entry_match:
        indent = entry_match.group(1)
        replacement = (
            indent + 'let sender = message.fromName ?? ""\n'
            + indent + 'let meta = deletionDate.map { "\\(date) • Deleted \\($0)" } ?? date\n'
            + indent + 'entries.append(.message(message.fakeID, message, body, meta, kind, sender))'
        )
        u = u[:entry_match.start()] + replacement + u[entry_match.end():]
    elif ".message(message.fakeID, message, body, meta, kind, sender)" not in u and ".item(message.fakeID" not in u:
        raise SystemExit("History entry construction not recognized")

# The screen title already identifies History; don't repeat the same section header
# or leave a vague empty message that looks like a broken blank page.
u = u.replace(
    'return [.header("AyuGram History"), .empty("No deleted or edited messages yet.")]',
    'return [.empty("Messages deleted or edited after this version is installed will appear here.")]',
)
u = u.replace(
    'var entries: [AyuHistoryEntry] = [.header("AyuGram History")]',
    'var entries: [AyuHistoryEntry] = []',
)
if "Messages deleted or edited after this version is installed will appear here." not in u:
    raise SystemExit("History empty-state migration did not apply")
# Final, last-writer pass: ensure the actual source written to disk has chat-style bubbles.
# This runs after the sender/time metadata transforms, so they cannot restore the old width.
bubble_width_line = 'let bubbleWidth = min(max(params.width * 0.80, 220.0), min(params.width - 24.0, 340.0))'
u, bubble_width_count = re.subn(
    r'let bubbleWidth = [^\n]+',
    bubble_width_line,
    u,
    count=1,
)
if bubble_width_count != 1:
    raise SystemExit("Final History UI has no bubble-width line to style")
u = u.replace("self.timeLabel.textAlignment = .right", "self.timeLabel.textAlignment = .left", 1)
u = re.sub(
    r'self\.senderLabel\.text = [^\n]+',
    'self.senderLabel.text = outgoing ? "You" : (item.senderName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "User \\(item.message.fromID)" : item.senderName)',
    u,
    count=1,
)
u = re.sub(
    r'self\.timeLabel\.frame = CGRect\([^\n]+\)',
    'self.timeLabel.frame = CGRect(x: 14.0, y: footerY, width: bubbleWidth - 62.0, height: 20.0)',
    u,
    count=1,
)
if bubble_width_line not in u:
    raise SystemExit("Final Telegram-style History bubble width was not retained")
if 'let body = message.text.isEmpty ? "(media)' in u:
    raise SystemExit("History must not display the old generic (media) placeholder")
if 'body = "Media unavailable (' not in u:
    raise SystemExit("History needs a fallback if the archived media file is missing")
if "item.displayText.isEmpty && hasMedia ? 0.0" not in u:
    raise SystemExit("Empty text rows should collapse the body area when media preview is present")
if "AyuHistoryDisplay.mark(isDeleted: message.isDeleted, settings: settings)" not in u:
    raise SystemExit("Deleted/edited marker is missing from the History metadata line")
if "mediaLabel" in u[u.find("private func ayuHistoryEntries"):u.find("public func ayuGramHistoryScreen")]:
    raise SystemExit("History entries still reference the removed mediaLabel variable")

# Keep History ordered like a conversation: oldest at the top, newest at the bottom,
# then position the initial viewport on the newest captured message.
descending_loop = "for message in messages.sorted(by: { $0.fakeID > $1.fakeID }) {"
ascending_loop = "for message in messages.sorted(by: { $0.fakeID < $1.fakeID }) {"
if descending_loop in u:
    u = u.replace(descending_loop, ascending_loop, 1)
elif ascending_loop not in u:
    raise SystemExit("History message ordering loop not found")

old_list_state = """        let listState = ItemListNodeState(
            presentationData: ItemListPresentationData(presentationData),
            entries: ayuHistoryEntries(messages, settings: AyuGramRuntime.settings(accountID: accountID) ?? AyuSettings()),
            style: .blocks,
            animateChanges: false
        )"""
new_list_state = """        let historyEntries = ayuHistoryEntries(messages, settings: AyuGramRuntime.settings(accountID: accountID) ?? AyuSettings())
        let initialScrollToItem: ListViewScrollToItem? = {
            guard !messages.isEmpty, !historyEntries.isEmpty else {
                return nil
            }
            return ListViewScrollToItem(
                index: historyEntries.count - 1,
                position: .bottom(0.0),
                animated: false,
                curve: .Default(duration: 0.0),
                directionHint: .Down
            )
        }()
        let listState = ItemListNodeState(
            presentationData: ItemListPresentationData(presentationData),
            entries: historyEntries,
            style: .blocks,
            initialScrollToItem: initialScrollToItem,
            animateChanges: false
        )"""
if old_list_state in u:
    u = u.replace(old_list_state, new_list_state, 1)
elif "initialScrollToItem: initialScrollToItem" not in u:
    raise SystemExit("Could not add initial scroll-to-latest for History")
if "position: .bottom(0.0)" not in u or "historyEntries.count - 1" not in u:
    raise SystemExit("History initial scroll-to-latest contract missing")
if "let outgoing = item.message.fromID == item.message.userID" not in u or "let bubbleX = outgoing ?" not in u:
    raise SystemExit("Incoming/outgoing message alignment missing")

ui.write_text(u)

# 8) Saved metadata also records sender and deletion time.
a = archive.read_text()
if '"senderName": message.fromName ?? "",' not in a:
    a = a.replace(
        '            "senderID": message.fromID,\n',
        '            "senderID": message.fromID,\n            "senderName": message.fromName ?? "",\n',
        1,
    )
if '"deletedAt": message.deletedAt.map { NSNumber(value: $0) } ?? NSNull()' not in a:
    a = a.replace(
        '            "isDeleted": message.isDeleted\n',
        '            "isDeleted": message.isDeleted,\n            "deletedAt": message.deletedAt.map { NSNumber(value: $0) } ?? NSNull()\n',
        1,
    )
archive.write_text(a)

# 9) Runtime/static CI assertions for the exact requested behavior.

# Keep the user-facing Telegram settings screen free of the old AyuGram Preferences
# entry now that History is exposed directly from message/peer menus.
peer_settings_items = root / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoSettingsItems.swift"
peer_settings_actions = root / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoScreenSettingsActions.swift"
peer_screen = root / "submodules/TelegramUI/Components/PeerInfo/PeerInfoScreen/Sources/PeerInfoScreen.swift"
for path in [peer_settings_items, peer_settings_actions, peer_screen]:
    if not path.exists():
        raise SystemExit(f"Missing PeerInfo settings source: {path}")
if "AyuGram Preferences" in peer_settings_items.read_text() or "openSettings(.ayuGram)" in peer_settings_items.read_text():
    raise SystemExit("Old AyuGram Preferences menu entry is still exposed")
if "case .ayuGram:" in peer_settings_actions.read_text():
    raise SystemExit("Old AyuGram Preferences navigation route is still exposed")
if "case ayuGram" in peer_screen.read_text():
    raise SystemExit("Old AyuGram Preferences settings case is still exposed")

peer_menu_text = peer_menu.read_text()
if "AyuGram History" not in peer_menu_text or "dialogID: self.peerId.toInt64()" not in peer_menu_text or 'UIImage(bundleImageName: "Chat/Context Menu/Save")' not in peer_menu_text:
    raise SystemExit("PeerInfo three-dots History integration not present")
if "public let fromName: String?" not in message_text or "public let deletedAt: Int32?" not in message_text:
    raise SystemExit("History sender/deletion metadata model missing")
if "senderNames: [Int32: String]" not in capture.read_text():
    raise SystemExit("Deleted capture sender-name contract missing")
save_action_count = context_menu_text.count("AyuGram Save")
if save_action_count != 2:
    raise SystemExit(f"Expected two AyuGram Save entry points (message menu + media viewer); found {save_action_count}")
for save_tail in context_menu_text.split("AyuGram Save")[1:]:
    action_tail = save_tail.split("})))", 1)[0]
    if "isCopyProtected()" in action_tail or "containsSecretMedia" in action_tail:
        raise SystemExit("Manual AyuGram Save must not reuse Telegram copy-protection gate")
if 'let bubbleWidth = min(max(params.width * 0.80' not in u:
    raise SystemExit("Telegram-style narrow message bubble layout missing")
if 'self.senderLabel.textColor = UIColor { trait in' not in u or 'User \\(item.message.fromID)' not in u:
    raise SystemExit("Telegram-style sender styling or fallback missing")
if 'AVAssetImageGenerator(asset: asset)' not in u or 'generateCGImagesAsynchronously' not in u:
    raise SystemExit("Video thumbnail preview implementation missing")
if 'Unknown sender' in u:
    raise SystemExit("History must not fall back to the vague Unknown sender label")
if 'self.timeLabel.frame = CGRect(x: 14.0, y: footerY, width: bubbleWidth - 62.0' not in u:
    raise SystemExit("History message/deletion timestamps would be clipped")

if 'Deleted \\($0)' not in u:
    raise SystemExit("History deleted-at presentation missing")

# Automatic History must archive media privately and persist message/text history in Postbox.
# It must never write text into the visible Saved files unless the user explicitly taps Save.
capture_text = capture.read_text()
old_deleted_capture_guard = "guard settingsStore?.settings.saveDeletedMessages == true else {"
new_deleted_capture_guard = "guard settingsStore?.settings.saveDeletedMessages != false else {"
if old_deleted_capture_guard in capture_text:
    capture_text = capture_text.replace(old_deleted_capture_guard, new_deleted_capture_guard, 1)
elif new_deleted_capture_guard not in capture_text:
    raise SystemExit("Deleted-message capture settings guard anchor not found")
capture.write_text(capture_text, encoding="utf-8")
deleted_capture = capture_text.split("public static func saveNow", 1)[0]
edited_capture = capture_text.split("public static func captureEdited", 1)[1]

if "AyuGramMediaArchive.archive(" not in deleted_capture:
    raise SystemExit("Automatic deleted-media History archive call is missing")
if "AyuGramPostboxHistoryStore.appendDeleted" not in deleted_capture:
    raise SystemExit("Deleted-message Postbox History persistence is missing")
if "settingsStore?.settings.saveDeletedMessages != false" not in deleted_capture:
    raise SystemExit("Deleted-message capture must default ON when settings cannot be read")
if "saveToSaved" in deleted_capture:
    raise SystemExit("Automatic deleted-message capture must not write to Saved")
if "AyuGramMediaArchive.archive(" not in edited_capture:
    raise SystemExit("Automatic edited-media History archive call is missing")
if "AyuGramPostboxHistoryStore.appendEdited" not in edited_capture:
    raise SystemExit("Edited-message Postbox History persistence is missing")
if "saveToSaved" in edited_capture:
    raise SystemExit("Automatic edited-message capture must not write to Saved")

# Manual Save contract remains untouched and must still route through the existing API.
if context_menu_text.count("AyuGram Save") != 2:
    raise SystemExit("Message-menu and media-viewer AyuGram Save actions must both remain present")
if context_menu_text.count("AyuGramCaptureService.saveNow(") != 2:
    raise SystemExit("Both AyuGram Save entry points must route through saveNow")

# History media is private app data, never the user-visible Documents tree.
media_archive_text = archive.read_text()
if '.documentDirectory' in media_archive_text[media_archive_text.find('public static func archive'):]:
    raise SystemExit("Automatic History media must not use Documents")
if '.applicationSupportDirectory' not in media_archive_text:
    raise SystemExit("Automatic History media must use Application Support")
if '.appendingPathComponent("History", isDirectory: true)' not in media_archive_text:
    raise SystemExit("Automatic History storage path missing")
manual_save_body = capture_text.split("public static func saveNow", 1)[1].split("public static func captureEdited", 1)[0]
if "guard let archivedPath = archived.path" not in manual_save_body or "else if snapshot.text.isEmpty" not in manual_save_body:
    raise SystemExit("Manual Save must reject unavailable media and empty content")
manual_storage_body = media_archive_text.split("public static func saveToSaved", 1)[1].split("public static func archive", 1)[0]
if "guard didSave else" not in manual_storage_body:
    raise SystemExit("Manual Save must not count metadata-only output as success")
if "didSave = true" in manual_storage_body.split("let metadata: [String: Any]", 1)[1]:
    raise SystemExit("Metadata-only output must not count as a saved item")
if "guard copiedResourceCount == resources.count, let firstPath else" not in media_archive_text:
    raise SystemExit("Automatic media archive must reject incomplete resource sets")
interactive_delete = root / "submodules/TelegramCore/Sources/TelegramEngine/Messages/DeleteMessagesInteractively.swift"
if not interactive_delete.exists() or "ayuAccountID: account.peerId.toInt64()" not in interactive_delete.read_text():
    raise SystemExit("Interactive user deletion is not wired to automatic History capture")
if "ayuAccountID: ayuAccountID ?? stateManager?.accountPeerId.toInt64()" not in interactive_delete.read_text():
    raise SystemExit("Interactive delete helper does not pass the active account into capture")
print("AyuGram History v7 applied: default-on deletion capture recovery + per-dialog History + unchanged Manual Save and saved/king.")

