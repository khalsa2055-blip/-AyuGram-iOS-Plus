#!/usr/bin/env python3
"""Replace AyuGram's Postbox-preferences history cache with an account-scoped SQLCipher/SQLite store."""
import re
import sqlite3
from pathlib import Path

root = Path("telegram-ios") if Path("telegram-ios").is_dir() else Path(".")
store_path = root / "submodules/AyuGramIOS/Sources/AyuGramPostboxHistoryStore.swift"
build_path = root / "submodules/AyuGramIOS/BUILD"

if not store_path.is_file():
    raise SystemExit(f"Missing AyuGram History store: {store_path}")
if not build_path.is_file():
    raise SystemExit(f"Missing AyuGram Bazel target: {build_path}")

source = r'''import Foundation
import Postbox
import BuildConfig
import sqlcipher

/// Legacy state models are retained only to import existing Postbox preferences
/// into SQLite once. New writes go exclusively to the SQLite database.
public struct AyuPostboxHistoryState: Codable, Equatable, Sendable {
    public var version: Int32
    public var nextFakeID: Int64
    public var messages: [AyuMessage]

    public init(version: Int32 = 1, nextFakeID: Int64 = 1, messages: [AyuMessage] = []) {
        self.version = version
        self.nextFakeID = nextFakeID
        self.messages = messages
    }
}

public struct AyuPostboxReceivedMessageState: Codable, Equatable, Sendable {
    public var messages: [AyuMessage]

    public init(messages: [AyuMessage] = []) {
        self.messages = messages
    }
}

public enum AyuGramPostboxHistoryStore {
    private static let legacyHistoryKey = ValueBoxKey("ayugram.messageHistory.v1")
    private static let legacyReceivedKey = ValueBoxKey("ayugram.receivedMessageCache.v1")
    private static let maximumEntries = 5000
    private static let maximumReceivedEntries = 2500
    private static let lock = NSRecursiveLock()
    // Keep one encrypted connection per account. Receive-cache hooks run inside
    // Postbox transactions; reopening/configuring SQLite and recreating indexes on
    // every history page caused avoidable synchronous I/O on the chat-load path.
    private final class DatabaseHandleStore: @unchecked Sendable {
        var values: [Int64: OpaquePointer] = [:]
    }
    private static let databaseHandles = DatabaseHandleStore()
    private static let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)

    private enum StoreError: Error, CustomStringConvertible {
        case sqlite(String)
        case invalidStatement

        var description: String {
            switch self {
            case let .sqlite(message):
                return message
            case .invalidStatement:
                return "SQLite failed to prepare a statement"
            }
        }
    }

    private enum Value {
        case integer(Int64)
        case text(String)
        case optionalText(String?)
        case null
    }

    // Keep the database separate from History media archives and Manual Save's
    // Documents/saved/king directory. Each Telegram account has its own file.
    private static func appGroupLocation() throws -> (rootPath: String, baseAppBundleId: String) {
        // AyuGramIOS is linked into the main Telegram app. Telegram's AppDelegate
        // uses the complete main-app bundle identifier here; only app extensions
        // strip their final extension suffix before resolving the shared group.
        guard let baseAppBundleId = Bundle.main.bundleIdentifier else {
            throw StoreError.sqlite("The Telegram app bundle identifier is unavailable")
        }
        let appGroupIdentifier = "group.\(baseAppBundleId)"
        guard let appGroupURL = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: appGroupIdentifier) else {
            throw StoreError.sqlite("The Telegram app group container is unavailable")
        }
        let rootURL = appGroupURL.appendingPathComponent("telegram-data", isDirectory: true)
        try FileManager.default.createDirectory(at: rootURL, withIntermediateDirectories: true)
        return (rootURL.path, baseAppBundleId)
    }

    private static func databaseURL(accountID: Int64) throws -> URL {
        let location = try appGroupLocation()
        let directory = URL(fileURLWithPath: location.rootPath, isDirectory: true)
            .appendingPathComponent("AyuGram", isDirectory: true)
            .appendingPathComponent("HistoryDatabase", isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        return directory.appendingPathComponent("account-\(accountID).sqlite", isDirectory: false)
    }

    private static func configureEncryption(_ database: OpaquePointer) throws {
        let location = try appGroupLocation()
        let parameters = BuildConfig.deviceSpecificEncryptionParameters(
            location.rootPath,
            baseAppBundleId: location.baseAppBundleId
        )
        guard parameters.key.count == 32, parameters.salt.count == 16 else {
            throw StoreError.sqlite("Telegram's SQLCipher key material has an invalid size")
        }
        let keyHex = (Array(parameters.key) + Array(parameters.salt))
            .map { String(format: "%02x", Int($0)) }
            .joined()
        try execute(database, "PRAGMA cipher_plaintext_header_size=32")
        try execute(database, "PRAGMA cipher_default_plaintext_header_size=32")
        try execute(database, "PRAGMA key=\"x'\(keyHex)'\"")
    }

    private static func errorMessage(_ database: OpaquePointer?) -> String {
        guard let database, let message = sqlite3_errmsg(database) else {
            return "unknown SQLite error"
        }
        return String(cString: message)
    }

    private static func execute(_ database: OpaquePointer, _ sql: String) throws {
        let result = sql.withCString { sqlite3_exec(database, $0, nil, nil, nil) }
        guard result == SQLITE_OK else {
            throw StoreError.sqlite(errorMessage(database))
        }
    }

    private static func prepare(_ database: OpaquePointer, _ sql: String) throws -> OpaquePointer {
        var statement: OpaquePointer?
        let result = sql.withCString { sqlite3_prepare_v2(database, $0, -1, &statement, nil) }
        guard result == SQLITE_OK, let statement else {
            throw StoreError.sqlite(errorMessage(database))
        }
        return statement
    }

    private static func bind(_ value: Value, to statement: OpaquePointer, at index: Int32) throws {
        let result: Int32
        switch value {
        case let .integer(number):
            result = sqlite3_bind_int64(statement, index, number)
        case let .text(string):
            result = string.withCString {
                sqlite3_bind_text(statement, index, $0, -1, transient)
            }
        case let .optionalText(optional):
            if let string = optional {
                result = string.withCString {
                    sqlite3_bind_text(statement, index, $0, -1, transient)
                }
            } else {
                result = sqlite3_bind_null(statement, index)
            }
        case .null:
            result = sqlite3_bind_null(statement, index)
        }
        guard result == SQLITE_OK else {
            throw StoreError.sqlite("SQLite bind failed with code \(result)")
        }
    }

    private static func bind(_ values: [Value], to statement: OpaquePointer) throws {
        for (offset, value) in values.enumerated() {
            try bind(value, to: statement, at: Int32(offset + 1))
        }
    }

    private static func withTransaction<T>(_ database: OpaquePointer, body: () throws -> T) throws -> T {
        try execute(database, "BEGIN IMMEDIATE")
        do {
            let result = try body()
            try execute(database, "COMMIT")
            return result
        } catch {
            try? execute(database, "ROLLBACK")
            throw error
        }
    }

    private static func openDatabase(accountID: Int64) throws -> OpaquePointer {
        if let database = databaseHandles.values[accountID] {
            return database
        }

        let url = try databaseURL(accountID: accountID)
        var handle: OpaquePointer?
        let openResult = url.path.withCString {
            sqlite3_open_v2(
                $0,
                &handle,
                SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE | SQLITE_OPEN_FULLMUTEX,
                nil
            )
        }
        guard openResult == SQLITE_OK, let database = handle else {
            let message = errorMessage(handle)
            if let handle {
                sqlite3_close_v2(handle)
            }
            throw StoreError.sqlite(message)
        }

        do {
            sqlite3_busy_timeout(database, 5000)
            try configureEncryption(database)
            try execute(database, "PRAGMA journal_mode=WAL")
            try execute(database, "PRAGMA synchronous=NORMAL")
            try execute(database, "PRAGMA foreign_keys=ON")
            try execute(database, """
                CREATE TABLE IF NOT EXISTS history (
                    fake_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    dialog_id INTEGER NOT NULL,
                    peer_id INTEGER NOT NULL,
                    from_id INTEGER NOT NULL,
                    from_name TEXT,
                    topic_id INTEGER NOT NULL DEFAULT 0,
                    message_id INTEGER NOT NULL,
                    date INTEGER NOT NULL,
                    edit_date INTEGER NOT NULL DEFAULT 0,
                    text TEXT NOT NULL,
                    media_path TEXT,
                    mime_type TEXT,
                    is_deleted INTEGER NOT NULL,
                    deleted_at INTEGER
                )
                """)
            try execute(database, """
                CREATE INDEX IF NOT EXISTS history_dialog_lookup
                ON history(user_id, dialog_id, is_deleted, fake_id DESC)
                """)
            try execute(database, """
                CREATE INDEX IF NOT EXISTS history_revision_lookup
                ON history(user_id, dialog_id, message_id, is_deleted, fake_id DESC)
                """)
            // Used by Telegram's UpdateMinAvailableMessage cleanup to avoid
            // physically purging rows already archived as deleted by AyuGram.
            try execute(database, """
                CREATE INDEX IF NOT EXISTS history_deleted_peer_range_lookup
                ON history(user_id, dialog_id, is_deleted, message_id)
                """)
            // This partial index keeps the edited-history retention pass bounded
            // without indexing or evicting durable deleted-message snapshots.
            try execute(database, """
                CREATE INDEX IF NOT EXISTS history_edit_retention_lookup
                ON history(user_id, fake_id DESC)
                WHERE is_deleted=0
                """)
            try execute(database, """
                CREATE TABLE IF NOT EXISTS received_cache (
                    cache_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    dialog_id INTEGER NOT NULL,
                    peer_id INTEGER NOT NULL,
                    from_id INTEGER NOT NULL,
                    from_name TEXT,
                    topic_id INTEGER NOT NULL DEFAULT 0,
                    message_id INTEGER NOT NULL,
                    date INTEGER NOT NULL,
                    edit_date INTEGER NOT NULL DEFAULT 0,
                    text TEXT NOT NULL,
                    media_path TEXT,
                    mime_type TEXT,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    deleted_at INTEGER,
                    UNIQUE(user_id, dialog_id, topic_id, message_id)
                )
                """)
            try execute(database, """
                CREATE INDEX IF NOT EXISTS received_cache_recent_lookup
                ON received_cache(user_id, cache_id DESC)
                """)
            try execute(database, """
                CREATE TABLE IF NOT EXISTS migrations (
                    account_id INTEGER NOT NULL,
                    migration TEXT NOT NULL,
                    PRIMARY KEY(account_id, migration)
                )
                """)
            databaseHandles.values[accountID] = database
            return database
        } catch {
            sqlite3_close_v2(database)
            throw error
        }
    }

    private static func withDatabase<T>(accountID: Int64, body: (OpaquePointer) throws -> T) -> T? {
        lock.lock()
        defer { lock.unlock() }

        do {
            let database = try openDatabase(accountID: accountID)
            return try body(database)
        } catch {
            AyuGramCaptureService.recordDeletedRouteDiagnostic(
                "sqlite-store-error",
                received: 0,
                missing: 1
            )
            return nil
        }
    }


    private static func columnText(_ statement: OpaquePointer, _ index: Int32) -> String? {
        guard sqlite3_column_type(statement, index) != SQLITE_NULL,
              let text = sqlite3_column_text(statement, index) else {
            return nil
        }
        return String(cString: UnsafeRawPointer(text).assumingMemoryBound(to: CChar.self))
    }

    private static func readMessage(_ statement: OpaquePointer, forceFakeID: Int64? = nil) -> AyuMessage {
        let deletedAt: Int32? = sqlite3_column_type(statement, 14) == SQLITE_NULL
            ? nil
            : sqlite3_column_int(statement, 14)
        return AyuMessage(
            fakeID: forceFakeID ?? sqlite3_column_int64(statement, 0),
            userID: sqlite3_column_int64(statement, 1),
            dialogID: sqlite3_column_int64(statement, 2),
            peerID: sqlite3_column_int64(statement, 3),
            fromID: sqlite3_column_int64(statement, 4),
            fromName: columnText(statement, 5),
            topicID: sqlite3_column_int64(statement, 6),
            messageID: sqlite3_column_int(statement, 7),
            date: sqlite3_column_int(statement, 8),
            editDate: sqlite3_column_int(statement, 9),
            text: columnText(statement, 10) ?? "",
            mediaPath: columnText(statement, 11),
            mimeType: columnText(statement, 12),
            isDeleted: sqlite3_column_int(statement, 13) != 0,
            deletedAt: deletedAt
        )
    }

    private static let historyColumns = """
        fake_id, user_id, dialog_id, peer_id, from_id, from_name,
        topic_id, message_id, date, edit_date, text, media_path, mime_type,
        is_deleted, deleted_at
        """

    private static func selectMessages(
        _ database: OpaquePointer,
        sql: String,
        values: [Value],
        received: Bool = false
    ) throws -> [AyuMessage] {
        let statement = try prepare(database, sql)
        defer { sqlite3_finalize(statement) }
        try bind(values, to: statement)
        var messages: [AyuMessage] = []
        while true {
            let result = sqlite3_step(statement)
            if result == SQLITE_DONE {
                break
            }
            guard result == SQLITE_ROW else {
                throw StoreError.sqlite(errorMessage(database))
            }
            messages.append(readMessage(statement, forceFakeID: received ? 0 : nil))
        }
        return messages
    }

    private static func historyValues(_ message: AyuMessage) -> [Value] {
        [
            .integer(message.userID),
            .integer(message.dialogID),
            .integer(message.peerID),
            .integer(message.fromID),
            .optionalText(message.fromName),
            .integer(message.topicID),
            .integer(Int64(message.messageID)),
            .integer(Int64(message.date)),
            .integer(Int64(message.editDate)),
            .text(message.text),
            .optionalText(message.mediaPath),
            .optionalText(message.mimeType),
            .integer(message.isDeleted ? 1 : 0),
            message.deletedAt.map { .integer(Int64($0)) } ?? .null
        ]
    }

    private static func insertHistory(
        _ database: OpaquePointer,
        message: AyuMessage,
        preserveFakeID: Bool = false
    ) throws -> Int64 {
        let sql: String
        let values: [Value]
        if preserveFakeID, message.fakeID > 0 {
            sql = """
                INSERT OR IGNORE INTO history (
                    fake_id, user_id, dialog_id, peer_id, from_id, from_name, topic_id,
                    message_id, date, edit_date, text, media_path, mime_type, is_deleted, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """
            values = [.integer(message.fakeID)] + historyValues(message)
        } else {
            sql = """
                INSERT INTO history (
                    user_id, dialog_id, peer_id, from_id, from_name, topic_id,
                    message_id, date, edit_date, text, media_path, mime_type, is_deleted, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """
            values = historyValues(message)
        }
        let statement = try prepare(database, sql)
        defer { sqlite3_finalize(statement) }
        try bind(values, to: statement)
        let result = sqlite3_step(statement)
        guard result == SQLITE_DONE else {
            throw StoreError.sqlite(errorMessage(database))
        }
        return sqlite3_last_insert_rowid(database)
    }

    private static let receivedUpsertSQL = """
        INSERT INTO received_cache (
            user_id, dialog_id, peer_id, from_id, from_name, topic_id,
            message_id, date, edit_date, text, media_path, mime_type, is_deleted, deleted_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, dialog_id, topic_id, message_id) DO UPDATE SET
            peer_id=excluded.peer_id,
            from_id=excluded.from_id,
            from_name=excluded.from_name,
            date=excluded.date,
            edit_date=excluded.edit_date,
            text=excluded.text,
            media_path=excluded.media_path,
            mime_type=excluded.mime_type,
            is_deleted=excluded.is_deleted,
            deleted_at=excluded.deleted_at
        """

    private static func insertReceived(_ database: OpaquePointer, message: AyuMessage) throws {
        let statement = try prepare(database, receivedUpsertSQL)
        defer { sqlite3_finalize(statement) }
        try insertReceived(database, statement: statement, message: message)
    }

    private static func insertReceived(
        _ database: OpaquePointer,
        statement: OpaquePointer,
        message: AyuMessage
    ) throws {
        let resetResult = sqlite3_reset(statement)
        guard resetResult == SQLITE_OK else {
            throw StoreError.sqlite(errorMessage(database))
        }
        let clearResult = sqlite3_clear_bindings(statement)
        guard clearResult == SQLITE_OK else {
            throw StoreError.sqlite(errorMessage(database))
        }
        try bind(historyValues(message), to: statement)
        let result = sqlite3_step(statement)
        guard result == SQLITE_DONE else {
            throw StoreError.sqlite(errorMessage(database))
        }
    }

    private static func historyDuplicateExists(_ database: OpaquePointer, message: AyuMessage) throws -> Bool {
        let statement = try prepare(database, """
            SELECT 1 FROM history
            WHERE user_id=? AND dialog_id=? AND topic_id=? AND message_id=?
              AND is_deleted=? AND edit_date=? AND text=?
              AND COALESCE(media_path, '')=COALESCE(?, '')
              AND COALESCE(mime_type, '')=COALESCE(?, '')
            LIMIT 1
            """)
        defer { sqlite3_finalize(statement) }
        let values: [Value] = [
            .integer(message.userID),
            .integer(message.dialogID),
            .integer(message.topicID),
            .integer(Int64(message.messageID)),
            .integer(message.isDeleted ? 1 : 0),
            .integer(Int64(message.editDate)),
            .text(message.text),
            .optionalText(message.mediaPath),
            .optionalText(message.mimeType)
        ]
        try bind(values, to: statement)
        let result = sqlite3_step(statement)
        if result == SQLITE_ROW {
            return true
        }
        guard result == SQLITE_DONE else {
            throw StoreError.sqlite(errorMessage(database))
        }
        return false
    }

    private static func appendInDatabase(
        _ database: OpaquePointer,
        snapshots: [AyuMessage],
        deleted: Bool
    ) throws -> (messages: [AyuMessage], removedMediaPaths: [String]) {
        guard !snapshots.isEmpty else { return ([], []) }
        let deletedAtNow = Int32(Date().timeIntervalSince1970)
        var stored: [AyuMessage] = []
        stored.reserveCapacity(snapshots.count)

        for snapshot in snapshots {
            let value = AyuMessage(
                fakeID: 0,
                userID: snapshot.userID,
                dialogID: snapshot.dialogID,
                peerID: snapshot.peerID,
                fromID: snapshot.fromID,
                fromName: snapshot.fromName,
                topicID: snapshot.topicID,
                messageID: snapshot.messageID,
                date: snapshot.date,
                editDate: snapshot.editDate,
                text: snapshot.text,
                mediaPath: snapshot.mediaPath,
                mimeType: snapshot.mimeType,
                isDeleted: deleted,
                deletedAt: deleted ? (snapshot.deletedAt ?? deletedAtNow) : nil
            )
            if try historyDuplicateExists(database, message: value) {
                continue
            }
            let identifier = try insertHistory(database, message: value)
            stored.append(AyuMessage(
                fakeID: identifier,
                userID: value.userID,
                dialogID: value.dialogID,
                peerID: value.peerID,
                fromID: value.fromID,
                fromName: value.fromName,
                topicID: value.topicID,
                messageID: value.messageID,
                date: value.date,
                editDate: value.editDate,
                text: value.text,
                mediaPath: value.mediaPath,
                mimeType: value.mimeType,
                isDeleted: value.isDeleted,
                deletedAt: value.deletedAt
            ))
        }

        var removedMediaPaths: [String] = []
        if let accountID = snapshots.first?.userID {
            let paths = try prepare(database, """
                SELECT media_path FROM history
                WHERE user_id=? AND is_deleted=0 AND fake_id NOT IN (
                    SELECT fake_id FROM history WHERE user_id=? AND is_deleted=0
                    ORDER BY fake_id DESC LIMIT ?
                )
                AND media_path IS NOT NULL
                """)
            defer { sqlite3_finalize(paths) }
            try bind([.integer(accountID), .integer(accountID), .integer(Int64(maximumEntries))], to: paths)
            while true {
                let result = sqlite3_step(paths)
                if result == SQLITE_DONE {
                    break
                }
                guard result == SQLITE_ROW else {
                    throw StoreError.sqlite(errorMessage(database))
                }
                if let path = columnText(paths, 0) {
                    removedMediaPaths.append(path)
                }
            }

            let trim = try prepare(database, """
                DELETE FROM history
                WHERE user_id=? AND is_deleted=0 AND fake_id NOT IN (
                    SELECT fake_id FROM history WHERE user_id=? AND is_deleted=0
                    ORDER BY fake_id DESC LIMIT ?
                )
                """)
            defer { sqlite3_finalize(trim) }
            try bind([.integer(accountID), .integer(accountID), .integer(Int64(maximumEntries))], to: trim)
            guard sqlite3_step(trim) == SQLITE_DONE else {
                throw StoreError.sqlite(errorMessage(database))
            }
        }
        return (stored, removedMediaPaths)
    }


    private static func receivedMessages(
        _ database: OpaquePointer,
        userID: Int64
    ) throws -> [AyuMessage] {
        return try selectMessages(
            database,
            sql: "SELECT cache_id AS fake_id, user_id, dialog_id, peer_id, from_id, from_name, topic_id, message_id, date, edit_date, text, media_path, mime_type, is_deleted, deleted_at FROM received_cache WHERE user_id=? ORDER BY cache_id ASC",
            values: [.integer(userID)],
            received: true
        )
    }

    private static func samePayload(_ lhs: AyuMessage, _ rhs: AyuMessage) -> Bool {
        lhs.userID == rhs.userID
            && lhs.dialogID == rhs.dialogID
            && lhs.peerID == rhs.peerID
            && lhs.fromID == rhs.fromID
            && lhs.fromName == rhs.fromName
            && lhs.topicID == rhs.topicID
            && lhs.messageID == rhs.messageID
            && lhs.date == rhs.date
            && lhs.editDate == rhs.editDate
            && lhs.text == rhs.text
            && lhs.mediaPath == rhs.mediaPath
            && lhs.mimeType == rhs.mimeType
    }

    private static func historyRevisionDirectory(mediaPath: String) -> URL? {
        guard let appSupport = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first else {
            return nil
        }
        let historyRoot = appSupport
            .appendingPathComponent("AyuGram", isDirectory: true)
            .appendingPathComponent("History", isDirectory: true)
            .standardizedFileURL
        let revisionDirectory = URL(fileURLWithPath: mediaPath)
            .standardizedFileURL
            .deletingLastPathComponent()
        let rootPath = historyRoot.path
        let revisionName = revisionDirectory.lastPathComponent
        // Manual Save owns its own immutable archive folders. Do not remove them
        // here: manual Save and Documents/saved/king are outside this cleanup path.
        let isHistoryRevision = revisionName == "deleted"
            || revisionName.hasPrefix("edit-")
            || revisionName.hasPrefix("received-")
        guard isHistoryRevision,
              revisionDirectory.path.hasPrefix(rootPath + "/"),
              revisionDirectory.pathComponents.count == historyRoot.pathComponents.count + 4 else {
            return nil
        }
        return revisionDirectory
    }

    // Detach unreferenced revisions while the database lock is held, then delete
    // their contents after releasing it. A same-parent rename is metadata-only and
    // prevents a later row from reusing the original path from being deleted.
    private static func removeOrphanReceivedArchives(_ database: OpaquePointer, mediaPaths: [String]) throws -> [URL] {
        guard !mediaPaths.isEmpty else { return [] }
        let reference = try prepare(database, """
            SELECT 1 FROM history WHERE media_path=?
            UNION ALL
            SELECT 1 FROM received_cache WHERE media_path=?
            LIMIT 1
            """)
        defer { sqlite3_finalize(reference) }

        var visited: Set<String> = []
        var quarantinedDirectories: [URL] = []
        for mediaPath in mediaPaths {
            guard let directory = historyRevisionDirectory(mediaPath: mediaPath),
                  visited.insert(directory.path).inserted else {
                continue
            }
            sqlite3_reset(reference)
            sqlite3_clear_bindings(reference)
            try bind([.text(mediaPath), .text(mediaPath)], to: reference)
            let result = sqlite3_step(reference)
            if result == SQLITE_DONE {
                let quarantinedDirectory = directory.deletingLastPathComponent()
                    .appendingPathComponent(".ayu-orphan-\(UUID().uuidString)", isDirectory: true)
                do {
                    if try AyuGramMediaArchive.moveOrphanReceivedArchive(
                        at: directory,
                        to: quarantinedDirectory
                    ) {
                        quarantinedDirectories.append(quarantinedDirectory)
                    }
                } catch {
                    // A failed detach leaves the original archive intact.
                }
            } else if result != SQLITE_ROW {
                throw StoreError.sqlite(errorMessage(database))
            }
        }
        return quarantinedDirectories
    }

    private static func trimReceived(_ database: OpaquePointer, userID: Int64) throws -> [String] {
        // Fast no-op for the common case. The account/cache index makes this
        // single-row look-ahead cheap and avoids two temporary sorts on every
        // ordinary Postbox receive batch.
        let overflowQuery = try prepare(database, """
            SELECT cache_id FROM received_cache
            WHERE user_id=?
            ORDER BY cache_id DESC
            LIMIT 1 OFFSET ?
            """)
        defer { sqlite3_finalize(overflowQuery) }
        try bind([.integer(userID), .integer(Int64(maximumReceivedEntries))], to: overflowQuery)
        let overflowResult = sqlite3_step(overflowQuery)
        if overflowResult == SQLITE_DONE {
            return []
        }
        guard overflowResult == SQLITE_ROW else {
            throw StoreError.sqlite(errorMessage(database))
        }
        let oldestOverflowID = sqlite3_column_int64(overflowQuery, 0)
        let resetResult = sqlite3_reset(overflowQuery)
        guard resetResult == SQLITE_OK else {
            throw StoreError.sqlite(errorMessage(database))
        }

        let pathsQuery = try prepare(database, """
            SELECT media_path FROM received_cache
            WHERE user_id=? AND cache_id<=? AND media_path IS NOT NULL
            """)
        defer { sqlite3_finalize(pathsQuery) }
        try bind([.integer(userID), .integer(oldestOverflowID)], to: pathsQuery)
        var mediaPaths: [String] = []
        while true {
            let result = sqlite3_step(pathsQuery)
            if result == SQLITE_DONE {
                break
            }
            guard result == SQLITE_ROW else {
                throw StoreError.sqlite(errorMessage(database))
            }
            if let path = columnText(pathsQuery, 0) {
                mediaPaths.append(path)
            }
        }

        let statement = try prepare(database, """
            DELETE FROM received_cache
            WHERE user_id=? AND cache_id<=?
            """)
        defer { sqlite3_finalize(statement) }
        try bind([.integer(userID), .integer(oldestOverflowID)], to: statement)
        guard sqlite3_step(statement) == SQLITE_DONE else {
            throw StoreError.sqlite(errorMessage(database))
        }
        return mediaPaths
    }

    private static func deleteReceivedRows(_ database: OpaquePointer, cacheIDs: [Int64]) throws {
        guard !cacheIDs.isEmpty else { return }
        let statement = try prepare(database, "DELETE FROM received_cache WHERE cache_id=?")
        defer { sqlite3_finalize(statement) }
        for identifier in cacheIDs {
            sqlite3_reset(statement)
            sqlite3_clear_bindings(statement)
            try bind(.integer(identifier), to: statement, at: 1)
            guard sqlite3_step(statement) == SQLITE_DONE else {
                throw StoreError.sqlite(errorMessage(database))
            }
        }
    }

    // Old installations stored both arrays in Postbox preferences. Import them
    // once per account and leave the old keys intact as a rollback safety copy.
    private static func migrateLegacyIfNeeded(transaction: Transaction, accountID: Int64) {
        _ = withDatabase(accountID: accountID) { database in
            let check = try prepare(database, "SELECT 1 FROM migrations WHERE account_id=? AND migration='postbox-preferences-v1' LIMIT 1")
            defer { sqlite3_finalize(check) }
            try bind(.integer(accountID), to: check, at: 1)
            let checkResult = sqlite3_step(check)
            if checkResult == SQLITE_ROW {
                return
            }
            guard checkResult == SQLITE_DONE else {
                throw StoreError.sqlite(errorMessage(database))
            }

            let oldHistory = transaction.getPreferencesEntry(key: legacyHistoryKey)?.get(AyuPostboxHistoryState.self)
                ?? AyuPostboxHistoryState()
            let oldReceived = transaction.getPreferencesEntry(key: legacyReceivedKey)?.get(AyuPostboxReceivedMessageState.self)
                ?? AyuPostboxReceivedMessageState()
            do {
                try withTransaction(database) {
                    for message in oldHistory.messages where message.userID == accountID {
                        _ = try insertHistory(database, message: message, preserveFakeID: true)
                    }
                    for message in oldReceived.messages where message.userID == accountID {
                        try insertReceived(database, message: message)
                    }
                    let marker = try prepare(database, """
                        INSERT OR REPLACE INTO migrations(account_id, migration)
                        VALUES (?, 'postbox-preferences-v1')
                        """)
                    defer { sqlite3_finalize(marker) }
                    try bind(.integer(accountID), to: marker, at: 1)
                    guard sqlite3_step(marker) == SQLITE_DONE else {
                        throw StoreError.sqlite(errorMessage(database))
                    }
                }
            } catch {
                AyuGramCaptureService.recordDeletedRouteDiagnostic("sqlite-migration-error", received: oldHistory.messages.count + oldReceived.messages.count)
                throw error
            }
        }
    }


    // MARK: - History reads

    private static func legacyAccountIDs(transaction: Transaction) -> [Int64] {
        let history = transaction.getPreferencesEntry(key: legacyHistoryKey)?.get(AyuPostboxHistoryState.self)
            ?? AyuPostboxHistoryState()
        let received = transaction.getPreferencesEntry(key: legacyReceivedKey)?.get(AyuPostboxReceivedMessageState.self)
            ?? AyuPostboxReceivedMessageState()
        return Array(Set(history.messages.map(\.userID) + received.messages.map(\.userID))).sorted()
    }

    public static func all(transaction: Transaction, userID: Int64? = nil, limit: Int = 500) -> [AyuMessage] {
        if let userID {
            return filtered(transaction: transaction, userID: userID, kind: .all, limit: limit)
        }
        let rows = legacyAccountIDs(transaction: transaction).flatMap { accountID in
            filtered(transaction: transaction, userID: accountID, kind: .all, limit: limit)
        }
        return Array(rows.sorted { $0.fakeID > $1.fakeID }.prefix(max(0, limit)))
    }

    /// IDs of archived deleted messages that must survive Telegram's
    /// UpdateMinAvailableMessage range cleanup. The composite index bounds this
    /// lookup to one account, peer and message-ID range.
    public static func deletedMessageIDs(
        transaction: Transaction,
        userID: Int64,
        dialogID: Int64,
        throughMessageID: Int32
    ) -> [Int32] {
        guard throughMessageID > 0 else { return [] }
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        return withDatabase(accountID: userID) { database in
            let statement = try prepare(
                database,
                "SELECT DISTINCT message_id FROM history WHERE user_id=? AND dialog_id=? AND is_deleted=1 AND message_id>=1 AND message_id<=? ORDER BY message_id ASC"
            )
            defer { sqlite3_finalize(statement) }
            try bind([.integer(userID), .integer(dialogID), .integer(Int64(throughMessageID))], to: statement)
            var result: [Int32] = []
            while true {
                let step = sqlite3_step(statement)
                if step == SQLITE_DONE {
                    break
                }
                guard step == SQLITE_ROW else {
                    throw StoreError.sqlite(errorMessage(database))
                }
                result.append(sqlite3_column_int(statement, 0))
            }
            return result
        } ?? []
    }

    public static func filtered(
        transaction: Transaction,
        userID: Int64? = nil,
        dialogID: Int64? = nil,
        kind: AyuHistoryKind = .all,
        limit: Int = 500
    ) -> [AyuMessage] {
        guard let userID else {
            let rows = legacyAccountIDs(transaction: transaction).flatMap { accountID in
                filtered(transaction: transaction, userID: accountID, dialogID: dialogID, kind: kind, limit: limit)
            }
            return Array(rows.sorted { $0.fakeID > $1.fakeID }.prefix(max(0, limit)))
        }
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        return withDatabase(accountID: userID) { database in
            var clauses = ["user_id=?"]
            var values: [Value] = [.integer(userID)]
            if let dialogID {
                clauses.append("dialog_id=?")
                values.append(.integer(dialogID))
            }
            switch kind {
            case .all:
                break
            case .deleted:
                clauses.append("is_deleted=1")
            case .edited:
                clauses.append("is_deleted=0")
            }
            values.append(.integer(Int64(max(0, limit))))
            let sql = "SELECT \(historyColumns) FROM history WHERE \(clauses.joined(separator: " AND ")) ORDER BY fake_id DESC LIMIT ?"
            return (try? selectMessages(database, sql: sql, values: values)) ?? []
        } ?? []
    }

    public static func deleted(
        transaction: Transaction,
        userID: Int64,
        dialogID: Int64,
        topicID: Int64 = 0,
        query: String? = nil,
        limit: Int = 100
    ) -> [AyuMessage] {
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        return withDatabase(accountID: userID) { database in
            let normalizedQuery = query?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            var sql = "SELECT \(historyColumns) FROM history WHERE user_id=? AND dialog_id=? AND is_deleted=1"
            var values: [Value] = [.integer(userID), .integer(dialogID)]
            if topicID != 0 {
                sql += " AND topic_id=?"
                values.append(.integer(topicID))
            }
            if !normalizedQuery.isEmpty {
                sql += " AND LOWER(text) LIKE '%' || LOWER(?) || '%'"
                values.append(.text(normalizedQuery))
            }
            sql += " ORDER BY message_id DESC, fake_id DESC LIMIT ?"
            values.append(.integer(Int64(max(0, limit))))
            return (try? selectMessages(database, sql: sql, values: values)) ?? []
        } ?? []
    }

    public static func revisions(
        transaction: Transaction,
        userID: Int64,
        dialogID: Int64,
        messageID: Int32,
        limit: Int = 100
    ) -> [AyuMessage] {
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        return withDatabase(accountID: userID) { database in
            let sql = "SELECT \(historyColumns) FROM history WHERE user_id=? AND dialog_id=? AND message_id=? AND is_deleted=0 ORDER BY fake_id DESC LIMIT ?"
            let values: [Value] = [
                .integer(userID),
                .integer(dialogID),
                .integer(Int64(messageID)),
                .integer(Int64(max(0, limit)))
            ]
            return (try? selectMessages(database, sql: sql, values: values)) ?? []
        } ?? []
    }

    // MARK: - History writes

    @discardableResult
    public static func appendDeleted(transaction: Transaction, messages snapshots: [AyuMessage]) -> [AyuMessage] {
        append(transaction: transaction, snapshots: snapshots, deleted: true)
    }

    @discardableResult
    public static func appendEdited(transaction: Transaction, messages snapshots: [AyuMessage]) -> [AyuMessage] {
        append(transaction: transaction, snapshots: snapshots, deleted: false)
    }

    private static func append(
        transaction: Transaction,
        snapshots: [AyuMessage],
        deleted: Bool
    ) -> [AyuMessage] {
        guard !snapshots.isEmpty else { return [] }
        var result: [AyuMessage] = []
        for accountID in Set(snapshots.map(\.userID)) {
            migrateLegacyIfNeeded(transaction: transaction, accountID: accountID)
            let scoped = snapshots.filter { $0.userID == accountID }
            let saved = withDatabase(accountID: accountID) { database in
                try withTransaction(database) {
                    try appendInDatabase(database, snapshots: scoped, deleted: deleted)
                }
            }
            if let saved {
                result.append(contentsOf: saved.messages)
                _ = withDatabase(accountID: accountID) { database in
                    try removeOrphanReceivedArchives(database, mediaPaths: saved.removedMediaPaths)
                }
            }
        }
        return result
    }


    public static func clearDeleted(
        transaction: Transaction,
        userID: Int64,
        dialogID: Int64,
        topicID: Int64 = 0
    ) {
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        let removedMediaPaths = withDatabase(accountID: userID) { database in
            try withTransaction(database) {
                let query = topicID == 0
                    ? "SELECT media_path FROM history WHERE user_id=? AND dialog_id=? AND is_deleted=1 AND media_path IS NOT NULL"
                    : "SELECT media_path FROM history WHERE user_id=? AND dialog_id=? AND topic_id=? AND is_deleted=1 AND media_path IS NOT NULL"
                let paths = try prepare(database, query)
                defer { sqlite3_finalize(paths) }
                let values: [Value] = topicID == 0
                    ? [.integer(userID), .integer(dialogID)]
                    : [.integer(userID), .integer(dialogID), .integer(topicID)]
                try bind(values, to: paths)
                var mediaPaths: [String] = []
                while true {
                    let result = sqlite3_step(paths)
                    if result == SQLITE_DONE { break }
                    guard result == SQLITE_ROW else {
                        throw StoreError.sqlite(errorMessage(database))
                    }
                    if let path = columnText(paths, 0) {
                        mediaPaths.append(path)
                    }
                }

                let sql = topicID == 0
                    ? "DELETE FROM history WHERE user_id=? AND dialog_id=? AND is_deleted=1"
                    : "DELETE FROM history WHERE user_id=? AND dialog_id=? AND topic_id=? AND is_deleted=1"
                let statement = try prepare(database, sql)
                defer { sqlite3_finalize(statement) }
                try bind(values, to: statement)
                guard sqlite3_step(statement) == SQLITE_DONE else {
                    throw StoreError.sqlite(errorMessage(database))
                }
                return mediaPaths
            }
        }
        if let removedMediaPaths {
            _ = withDatabase(accountID: userID) { database in
                try removeOrphanReceivedArchives(database, mediaPaths: removedMediaPaths)
            }
        }
    }

    public static func clearDeletedForAccount(transaction: Transaction, userID: Int64) {
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        let removedMediaPaths = withDatabase(accountID: userID) { database in
            try withTransaction(database) {
                let paths = try prepare(database, "SELECT media_path FROM history WHERE user_id=? AND is_deleted=1 AND media_path IS NOT NULL")
                defer { sqlite3_finalize(paths) }
                try bind(.integer(userID), to: paths, at: 1)
                var mediaPaths: [String] = []
                while true {
                    let result = sqlite3_step(paths)
                    if result == SQLITE_DONE { break }
                    guard result == SQLITE_ROW else {
                        throw StoreError.sqlite(errorMessage(database))
                    }
                    if let path = columnText(paths, 0) {
                        mediaPaths.append(path)
                    }
                }
                try execute(database, "DELETE FROM history WHERE user_id=\(userID) AND is_deleted=1")
                return mediaPaths
            }
        }
        if let removedMediaPaths {
            _ = withDatabase(accountID: userID) { database in
                try removeOrphanReceivedArchives(database, mediaPaths: removedMediaPaths)
            }
        }
    }

    public static func clearAll(transaction: Transaction, userID: Int64? = nil) {
        let accounts = userID.map { [$0] } ?? legacyAccountIDs(transaction: transaction)
        for accountID in accounts {
            migrateLegacyIfNeeded(transaction: transaction, accountID: accountID)
            let removedMediaPaths = withDatabase(accountID: accountID) { database in
                try withTransaction(database) {
                    var mediaPaths: [String] = []
                    for table in ["history", "received_cache"] {
                        let paths = try prepare(database, "SELECT media_path FROM \(table) WHERE user_id=? AND media_path IS NOT NULL")
                        defer { sqlite3_finalize(paths) }
                        try bind(.integer(accountID), to: paths, at: 1)
                        while true {
                            let result = sqlite3_step(paths)
                            if result == SQLITE_DONE { break }
                            guard result == SQLITE_ROW else {
                                throw StoreError.sqlite(errorMessage(database))
                            }
                            if let path = columnText(paths, 0) {
                                mediaPaths.append(path)
                            }
                        }
                        try execute(database, "DELETE FROM \(table) WHERE user_id=\(accountID)")
                    }
                    return mediaPaths
                }
            }
            if let removedMediaPaths {
                _ = withDatabase(accountID: accountID) { database in
                    try removeOrphanReceivedArchives(database, mediaPaths: removedMediaPaths)
                }
            }
        }
    }


    // MARK: - Received-message cache

    @discardableResult
    public static func cacheReceived(transaction: Transaction, messages snapshots: [AyuMessage]) -> Int {
        guard !snapshots.isEmpty else { return 0 }
        var changed = 0
        for accountID in Set(snapshots.map(\.userID)) {
            migrateLegacyIfNeeded(transaction: transaction, accountID: accountID)
            let scoped = snapshots.filter { $0.userID == accountID }
            let stored = withDatabase(accountID: accountID) { database in
                try withTransaction(database) {
                    var updated = 0
                    var obsoleteMediaPaths: [String] = []

                    func cacheKey(_ message: AyuMessage) -> String {
                        return "\(message.dialogID):\(message.topicID):\(message.messageID)"
                    }

                    // Load the existing rows for this Postbox update in bounded
                    // batches. The old implementation prepared one SELECT per
                    // message while the caller held Telegram's Postbox transaction.
                    var uniqueSnapshots: [AyuMessage] = []
                    var seenSnapshotKeys: Set<String> = []
                    uniqueSnapshots.reserveCapacity(scoped.count)
                    seenSnapshotKeys.reserveCapacity(scoped.count)
                    for snapshot in scoped {
                        if seenSnapshotKeys.insert(cacheKey(snapshot)).inserted {
                            uniqueSnapshots.append(snapshot)
                        }
                    }

                    var existingByKey: [String: AyuMessage] = [:]
                    existingByKey.reserveCapacity(uniqueSnapshots.count)
                    let keyBatchSize = 200
                    for offset in stride(from: 0, to: uniqueSnapshots.count, by: keyBatchSize) {
                        let upperBound = min(offset + keyBatchSize, uniqueSnapshots.count)
                        let keyBatch = uniqueSnapshots[offset..<upperBound]
                        let valuesClause = keyBatch.map { _ in "(?, ?, ?)" }.joined(separator: ",")
                        let sql = "WITH requested(dialog_id, topic_id, message_id) AS (VALUES \(valuesClause)) SELECT cache.cache_id AS fake_id, cache.user_id, cache.dialog_id, cache.peer_id, cache.from_id, cache.from_name, cache.topic_id, cache.message_id, cache.date, cache.edit_date, cache.text, cache.media_path, cache.mime_type, cache.is_deleted, cache.deleted_at FROM requested AS keys INNER JOIN received_cache AS cache ON cache.user_id=? AND cache.dialog_id=keys.dialog_id AND cache.topic_id=keys.topic_id AND cache.message_id=keys.message_id"
                        var values: [Value] = []
                        values.reserveCapacity(keyBatch.count * 3 + 1)
                        for snapshot in keyBatch {
                            values.append(.integer(snapshot.dialogID))
                            values.append(.integer(snapshot.topicID))
                            values.append(.integer(Int64(snapshot.messageID)))
                        }
                        values.append(.integer(accountID))
                        let rows = try selectMessages(database, sql: sql, values: values, received: true)
                        for row in rows {
                            existingByKey[cacheKey(row)] = row
                        }
                    }

                    var upsertStatement: OpaquePointer?
                    defer {
                        if let upsertStatement {
                            sqlite3_finalize(upsertStatement)
                        }
                    }

                    // Process snapshots in their original order, updating the map
                    // after every upsert so duplicate keys retain the old semantics.
                    for snapshot in scoped {
                        let key = cacheKey(snapshot)
                        let existing = existingByKey[key]

                        // A partially loaded page must not erase a completed media
                        // archive already saved for the same Telegram revision.
                        let keepExistingMedia = existing?.editDate == snapshot.editDate
                            && snapshot.mediaPath == nil
                            && existing?.mediaPath != nil
                        let value = AyuMessage(
                            fakeID: snapshot.fakeID,
                            userID: snapshot.userID,
                            dialogID: snapshot.dialogID,
                            peerID: snapshot.peerID,
                            fromID: snapshot.fromID,
                            fromName: snapshot.fromName,
                            topicID: snapshot.topicID,
                            messageID: snapshot.messageID,
                            date: snapshot.date,
                            editDate: snapshot.editDate,
                            text: snapshot.text,
                            mediaPath: keepExistingMedia ? existing?.mediaPath : snapshot.mediaPath,
                            mimeType: keepExistingMedia ? existing?.mimeType : snapshot.mimeType,
                            isDeleted: snapshot.isDeleted,
                            deletedAt: snapshot.deletedAt
                        )
                        if let previousPath = existing?.mediaPath,
                           previousPath != value.mediaPath {
                            obsoleteMediaPaths.append(previousPath)
                        }
                        if existing.map({ samePayload($0, value) }) != true {
                            if upsertStatement == nil {
                                upsertStatement = try prepare(database, receivedUpsertSQL)
                            }
                            if let upsertStatement {
                                try insertReceived(database, statement: upsertStatement, message: value)
                            }
                            existingByKey[key] = value
                            updated += 1
                        }
                    }
                    let evictedMediaPaths = try trimReceived(database, userID: accountID)
                    return (updated, obsoleteMediaPaths + evictedMediaPaths)
                }
            }
            if let stored {
                changed += stored.0
                _ = withDatabase(accountID: accountID) { database in
                    try removeOrphanReceivedArchives(database, mediaPaths: stored.1)
                }
            }
        }
        return changed
    }

    @discardableResult
    public static func promoteReceivedToDeleted(
        transaction: Transaction,
        userID: Int64,
        ids: [MessageId]
    ) -> [AyuMessage] {
        guard !ids.isEmpty else { return [] }
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        let promoted = withDatabase(accountID: userID) { database in
            try withTransaction(database) {
                var matches: [AyuMessage] = []
                var cacheIDs: [Int64] = []
                for id in ids {
                    let rows = try selectMessages(
                        database,
                        sql: "SELECT cache_id AS fake_id, user_id, dialog_id, peer_id, from_id, from_name, topic_id, message_id, date, edit_date, text, media_path, mime_type, is_deleted, deleted_at FROM received_cache WHERE user_id=? AND dialog_id=? AND message_id=?",
                        values: [.integer(userID), .integer(id.peerId.toInt64()), .integer(Int64(id.id))],
                        received: true
                    )
                    if !rows.isEmpty {
                        matches.append(contentsOf: rows)
                        let idsQuery = try prepare(database, "SELECT cache_id FROM received_cache WHERE user_id=? AND dialog_id=? AND message_id=?")
                        defer { sqlite3_finalize(idsQuery) }
                        try bind([.integer(userID), .integer(id.peerId.toInt64()), .integer(Int64(id.id))], to: idsQuery)
                        while true {
                            let result = sqlite3_step(idsQuery)
                            if result == SQLITE_DONE {
                                break
                            }
                            guard result == SQLITE_ROW else {
                                throw StoreError.sqlite(errorMessage(database))
                            }
                            cacheIDs.append(sqlite3_column_int64(idsQuery, 0))
                        }
                    }
                }
                guard !matches.isEmpty else { return (messages: [AyuMessage](), removedMediaPaths: [String]()) }
                try deleteReceivedRows(database, cacheIDs: cacheIDs)
                let now = Int32(Date().timeIntervalSince1970)
                let snapshots = matches.map { message in
                    AyuMessage(
                        fakeID: 0,
                        userID: message.userID,
                        dialogID: message.dialogID,
                        peerID: message.peerID,
                        fromID: message.fromID,
                        fromName: message.fromName,
                        topicID: message.topicID,
                        messageID: message.messageID,
                        date: message.date,
                        editDate: message.editDate,
                        text: message.text,
                        mediaPath: message.mediaPath,
                        mimeType: message.mimeType,
                        isDeleted: true,
                        deletedAt: now
                    )
                }
                let stored = try appendInDatabase(database, snapshots: snapshots, deleted: true)
                return (
                    messages: stored.messages,
                    removedMediaPaths: matches.compactMap(\.mediaPath) + stored.removedMediaPaths
                )
            }
        }
        guard let promoted else { return [] }
        _ = withDatabase(accountID: userID) { database in
            try removeOrphanReceivedArchives(database, mediaPaths: promoted.removedMediaPaths)
        }
        return promoted.messages
    }


    @discardableResult
    public static func promoteReceivedGlobalIDsToDeleted(
        transaction: Transaction,
        userID: Int64,
        globalIDs: [Int32],
        excluding resolvedMessageIds: [MessageId],
        allowedPeerNamespaces: Set<Int32>
    ) -> [AyuMessage] {
        guard !globalIDs.isEmpty else { return [] }
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        let promoted = withDatabase(accountID: userID) { database in
            try withTransaction(database) {
                let globalIDSet = Set(globalIDs)
                let resolved = Set(resolvedMessageIds.map { "\($0.peerId.toInt64()):\($0.id)" })
                let received = try receivedMessages(database, userID: userID)
                let matches = received.filter { message in
                    guard globalIDSet.contains(message.messageID) else { return false }
                    guard !resolved.contains("\(message.dialogID):\(message.messageID)") else { return false }
                    return allowedPeerNamespaces.contains(PeerId(message.dialogID).namespace._internalGetInt32Value())
                }
                guard !matches.isEmpty else { return (messages: [AyuMessage](), removedMediaPaths: [String]()) }
                let matchKeys = Set(matches.map { "\($0.dialogID):\($0.messageID)" })
                let actualRows = try prepare(database, """
                    SELECT cache_id, dialog_id, message_id FROM received_cache WHERE user_id=?
                    """)
                defer { sqlite3_finalize(actualRows) }
                try bind(.integer(userID), to: actualRows, at: 1)
                var deleteIDs: [Int64] = []
                while true {
                    let result = sqlite3_step(actualRows)
                    if result == SQLITE_DONE { break }
                    guard result == SQLITE_ROW else {
                        throw StoreError.sqlite(errorMessage(database))
                    }
                    let key = "\(sqlite3_column_int64(actualRows, 1)):\(sqlite3_column_int(actualRows, 2))"
                    if matchKeys.contains(key) {
                        deleteIDs.append(sqlite3_column_int64(actualRows, 0))
                    }
                }
                try deleteReceivedRows(database, cacheIDs: deleteIDs)
                let now = Int32(Date().timeIntervalSince1970)
                let snapshots = matches.map { message in
                    AyuMessage(
                        fakeID: 0,
                        userID: message.userID,
                        dialogID: message.dialogID,
                        peerID: message.peerID,
                        fromID: message.fromID,
                        fromName: message.fromName,
                        topicID: message.topicID,
                        messageID: message.messageID,
                        date: message.date,
                        editDate: message.editDate,
                        text: message.text,
                        mediaPath: message.mediaPath,
                        mimeType: message.mimeType,
                        isDeleted: true,
                        deletedAt: now
                    )
                }
                let stored = try appendInDatabase(database, snapshots: snapshots, deleted: true)
                return (
                    messages: stored.messages,
                    removedMediaPaths: matches.compactMap(\.mediaPath) + stored.removedMediaPaths
                )
            }
        }
        guard let promoted else { return [] }
        _ = withDatabase(accountID: userID) { database in
            try removeOrphanReceivedArchives(database, mediaPaths: promoted.removedMediaPaths)
        }
        return promoted.messages
    }


    public static func removeReceivedGlobalIDs(
        transaction: Transaction,
        userID: Int64,
        globalIDs: [Int32],
        excluding resolvedMessageIds: [MessageId],
        allowedPeerNamespaces: Set<Int32>
    ) {
        guard !globalIDs.isEmpty else { return }
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        let removedMediaPaths = withDatabase(accountID: userID) { database in
            try withTransaction(database) {
                let globalIDSet = Set(globalIDs)
                let resolved = Set(resolvedMessageIds.map { "\($0.peerId.toInt64()):\($0.id)" })
                let received = try receivedMessages(database, userID: userID)
                let keys = received.filter { message in
                    globalIDSet.contains(message.messageID)
                        && !resolved.contains("\(message.dialogID):\(message.messageID)")
                        && allowedPeerNamespaces.contains(PeerId(message.dialogID).namespace._internalGetInt32Value())
                }
                let targetKeys = Set(keys.map { "\($0.dialogID):\($0.messageID)" })
                let rows = try prepare(database, "SELECT cache_id, dialog_id, message_id FROM received_cache WHERE user_id=?")
                defer { sqlite3_finalize(rows) }
                try bind(.integer(userID), to: rows, at: 1)
                var deleteIDs: [Int64] = []
                while true {
                    let result = sqlite3_step(rows)
                    if result == SQLITE_DONE {
                        break
                    }
                    guard result == SQLITE_ROW else {
                        throw StoreError.sqlite(errorMessage(database))
                    }
                    let key = "\(sqlite3_column_int64(rows, 1)):\(sqlite3_column_int(rows, 2))"
                    if targetKeys.contains(key) {
                        deleteIDs.append(sqlite3_column_int64(rows, 0))
                    }
                }
                try deleteReceivedRows(database, cacheIDs: deleteIDs)
                return keys.compactMap(\.mediaPath)
            }
        }
        if let removedMediaPaths {
            _ = withDatabase(accountID: userID) { database in
                try removeOrphanReceivedArchives(database, mediaPaths: removedMediaPaths)
            }
        }
    }

    public static func removeReceived(transaction: Transaction, userID: Int64, ids: [MessageId]) {
        guard !ids.isEmpty else { return }
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        let removedMediaPaths = withDatabase(accountID: userID) { database in
            try withTransaction(database) {
                let targetKeys = Set(ids.map { "\($0.peerId.toInt64()):\($0.id)" })
                let received = try receivedMessages(database, userID: userID)
                let mediaPaths = received
                    .filter { targetKeys.contains("\($0.dialogID):\($0.messageID)") }
                    .compactMap(\.mediaPath)

                let statement = try prepare(database, "DELETE FROM received_cache WHERE user_id=? AND dialog_id=? AND message_id=?")
                defer { sqlite3_finalize(statement) }
                for id in ids {
                    sqlite3_reset(statement)
                    sqlite3_clear_bindings(statement)
                    try bind([
                        .integer(userID),
                        .integer(id.peerId.toInt64()),
                        .integer(Int64(id.id))
                    ], to: statement)
                    guard sqlite3_step(statement) == SQLITE_DONE else {
                        throw StoreError.sqlite(errorMessage(database))
                    }
                }
                return mediaPaths
            }
        }
        if let removedMediaPaths {
            _ = withDatabase(accountID: userID) { database in
                try removeOrphanReceivedArchives(database, mediaPaths: removedMediaPaths)
            }
        }
    }

}
'''


cleanup_helper = r"""    private static let mediaCleanupQueue = DispatchQueue(
        label: "org.ayugram.history-media-cleanup",
        qos: .utility
    )

    /// Reserve orphan directories on the utility queue. The same-parent rename is
    /// done under the database lock; recursive deletion happens only after unlock.
    private static func scheduleOrphanReceivedArchiveCleanup(accountID: Int64, mediaPaths: [String]) {
        guard !mediaPaths.isEmpty else { return }
        mediaCleanupQueue.async {
            let quarantinedDirectories = withDatabase(accountID: accountID) { database in
                try removeOrphanReceivedArchives(database, mediaPaths: mediaPaths)
            } ?? []
            for directory in quarantinedDirectories {
                try? FileManager.default.removeItem(at: directory)
            }
        }
    }

"""
source = source.replace(
    "    private static func trimReceived(_ database: OpaquePointer, userID: Int64) throws -> [String] {",
    cleanup_helper + "    private static func trimReceived(_ database: OpaquePointer, userID: Int64) throws -> [String] {",
    1,
)

cleanup_replacements = [
    (
        """                _ = withDatabase(accountID: accountID) { database in
                    try removeOrphanReceivedArchives(database, mediaPaths: saved.removedMediaPaths)
                }""",
        """                scheduleOrphanReceivedArchiveCleanup(accountID: accountID, mediaPaths: saved.removedMediaPaths)""",
        1,
        "append cleanup",
    ),
    (
        """            _ = withDatabase(accountID: userID) { database in
                try removeOrphanReceivedArchives(database, mediaPaths: removedMediaPaths)
            }""",
        """            scheduleOrphanReceivedArchiveCleanup(accountID: userID, mediaPaths: removedMediaPaths)""",
        4,
        "user cleanup routes",
    ),
    (
        """                _ = withDatabase(accountID: accountID) { database in
                    try removeOrphanReceivedArchives(database, mediaPaths: removedMediaPaths)
                }""",
        """                scheduleOrphanReceivedArchiveCleanup(accountID: accountID, mediaPaths: removedMediaPaths)""",
        1,
        "clear-all cleanup",
    ),
    (
        """                _ = withDatabase(accountID: accountID) { database in
                    try removeOrphanReceivedArchives(database, mediaPaths: stored.1)
                }""",
        """                if !stored.1.isEmpty {
                    scheduleOrphanReceivedArchiveCleanup(accountID: accountID, mediaPaths: stored.1)
                }""",
        1,
        "receive-cache cleanup",
    ),
    (
        """        _ = withDatabase(accountID: userID) { database in
            try removeOrphanReceivedArchives(database, mediaPaths: promoted.removedMediaPaths)
        }""",
        """        scheduleOrphanReceivedArchiveCleanup(accountID: userID, mediaPaths: promoted.removedMediaPaths)""",
        2,
        "promotion cleanup",
    ),
]
for old, new, expected, label in cleanup_replacements:
    count = source.count(old)
    if count != expected:
        raise SystemExit(f"{label}: expected {expected} cleanup call(s), found {count}")
    source = source.replace(old, new)


# Keep Before's asynchronous media completion working after the SQLite
# replacement. The media fetch reserves an edited row synchronously, then
# attaches its archived file by the stable (account_id, fake_id) pair.
update_media_method = """    public static func updateEditedMedia(
        transaction: Transaction,
        userID: Int64,
        fakeID: Int64,
        mediaPath: String,
        mimeType: String?
    ) {
        guard FileManager.default.fileExists(atPath: mediaPath) else {
            return
        }
        migrateLegacyIfNeeded(transaction: transaction, accountID: userID)
        _ = withDatabase(accountID: userID) { database in
            try withTransaction(database) {
                let statement = try prepare(database, "UPDATE history SET media_path=?, mime_type=? WHERE user_id=? AND fake_id=? AND is_deleted=0")
                defer { sqlite3_finalize(statement) }
                try bind([
                    .text(mediaPath),
                    .optionalText(mimeType),
                    .integer(userID),
                    .integer(fakeID)
                ], to: statement)
                guard sqlite3_step(statement) == SQLITE_DONE else {
                    throw StoreError.sqlite(errorMessage(database))
                }
                return sqlite3_changes(database) == 1
            }
        }
    }

"""
update_anchor = """    public static func clearDeleted(
"""
if "public static func updateEditedMedia(" not in source:
    if source.count(update_anchor) != 1:
        raise SystemExit("SQLite clearDeleted insertion anchor is not unique")
    source = source.replace(update_anchor, update_media_method + update_anchor, 1)

# Edited revisions are event records, not duplicate deletion events. Never
# collapse two edits that happen in the same second with identical text/media.
duplicate_anchor = '''    private static func historyDuplicateExists(_ database: OpaquePointer, message: AyuMessage) throws -> Bool {
        let statement = try prepare(database, """
'''
duplicate_replacement = '''    private static func historyDuplicateExists(_ database: OpaquePointer, message: AyuMessage) throws -> Bool {
        guard message.isDeleted else {
            return false
        }
        let statement = try prepare(database, """
'''
if duplicate_replacement not in source:
    if source.count(duplicate_anchor) != 1:
        raise SystemExit("SQLite edit deduplication anchor is not unique")
    source = source.replace(duplicate_anchor, duplicate_replacement, 1)

for marker in (
    "public static func updateEditedMedia(",
    "UPDATE history SET media_path=?, mime_type=? WHERE user_id=? AND fake_id=? AND is_deleted=0",
    "sqlite3_changes(database) == 1",
    "guard message.isDeleted else {",
):
    if marker not in source:
        raise SystemExit(f"SQLite Before integration invariant missing: {marker}")

store_path.write_text(source, encoding="utf-8")

build = build_path.read_text(encoding="utf-8")
dependencies = [
    '"//submodules/BuildConfig:BuildConfig",',
    '"//submodules/sqlcipher:sqlcipher",',
]
anchor = '"//submodules/Postbox:Postbox",'
for dependency in dependencies:
    if dependency not in build:
        if build.count(anchor) != 1:
            raise SystemExit("Could not uniquely locate the Postbox dependency in AyuGramIOS/BUILD")
        build = build.replace(anchor, anchor + "\n        " + dependency, 1)
build_path.write_text(build, encoding="utf-8")

required = [
    "import BuildConfig",
    "import sqlcipher",
    "BuildConfig.deviceSpecificEncryptionParameters",
    "PRAGMA key=",
    "CREATE TABLE IF NOT EXISTS history",
    "CREATE TABLE IF NOT EXISTS received_cache",
    "history_edit_retention_lookup",
    "WHERE user_id=? AND is_deleted=0 AND fake_id NOT IN (",
    "public static func cacheReceived(",
    "public static func updateEditedMedia(",
    "UPDATE history SET media_path=?, mime_type=? WHERE user_id=? AND fake_id=? AND is_deleted=0",
    "sqlite3_changes(database) == 1",
    "guard message.isDeleted else {",
    "let keepExistingMedia = existing?.editDate == snapshot.editDate",
    "mediaPath: keepExistingMedia ? existing?.mediaPath : snapshot.mediaPath",
    "private final class DatabaseHandleStore: @unchecked Sendable",
    "private static let databaseHandles = DatabaseHandleStore()",
    "databaseHandles.values[accountID] = database",
    "databaseHandles.values[accountID]",
    "private static func removeOrphanReceivedArchives(",
    "private static func historyRevisionDirectory(",
    "Documents/saved/king",
    "private static func historyRevisionDirectory(",
    "removedMediaPaths",
    "scheduleOrphanReceivedArchiveCleanup(accountID: accountID, mediaPaths: saved.removedMediaPaths)",
    "public static func promoteReceivedToDeleted(",
    "public static func promoteReceivedGlobalIDsToDeleted(",
    "private static func migrateLegacyIfNeeded(",
    "private static let receivedUpsertSQL",
    "insertReceived(database, statement: upsertStatement, message: value)",
    "existingByKey",
    "keyBatchSize = 200",
    "cache_id AS fake_id",
    "CREATE INDEX IF NOT EXISTS received_cache_recent_lookup",
    "LIMIT 1 OFFSET ?",
    "sqlite3_reset(overflowQuery)",
    "WHERE user_id=? AND cache_id<=?",
]
for marker in required:
    if marker not in source:
        raise SystemExit(f"SQLite history integration invariant missing: {marker}")

retention_body = source.split("private static func appendInDatabase(", 1)[1].split("private static func receivedMessages(", 1)[0]
if retention_body.count("WHERE user_id=? AND is_deleted=0 AND fake_id NOT IN (") != 2:
    raise SystemExit("Deleted-message retention regression: both media pruning and row trimming must exclude is_deleted=1")
if "ON history(user_id, fake_id DESC)\n                WHERE is_deleted=0" not in source:
    raise SystemExit("Edited-history retention must use the partial account index")
for clear_api in (
    "public static func clearDeleted(",
    "public static func clearDeletedForAccount(",
    "public static func clearAll(",
):
    if clear_api not in source:
        raise SystemExit(f"Explicit history clear API unexpectedly missing: {clear_api}")
if "WHERE user_id=? AND fake_id NOT IN (" in retention_body:
    raise SystemExit("Unfiltered history trimming could evict durable deleted-message records")
if "transaction.setPreferencesEntry(key: key" in source:
    raise SystemExit("History store still writes to Postbox preferences")
if source.count("removeOrphanReceivedArchives(database, mediaPaths:") != 1:
    raise SystemExit("Orphan media reservation must occur only inside the background cleanup helper")
orphan_cleanup_body = source.split("private static func removeOrphanReceivedArchives(", 1)[1].split("\n    }\n", 1)[0]
if "AyuGramMediaArchive.moveOrphanReceivedArchive(" not in orphan_cleanup_body:
    raise SystemExit("Orphan media cleanup must atomically detach the revision before deletion")
if "FileManager.default.removeItem(at: directory)" in orphan_cleanup_body:
    raise SystemExit("Recursive filesystem deletion must not run while the SQLite lock is held")
if "UUID().uuidString" not in orphan_cleanup_body:
    raise SystemExit("Orphan revision quarantine paths must be unique")
cleanup_worker = source.split("private static func scheduleOrphanReceivedArchiveCleanup(", 1)[1].split("\n    }\n", 1)[0]
if cleanup_worker.index("withDatabase(") > cleanup_worker.index("FileManager.default.removeItem(at: directory)"):
    raise SystemExit("Orphan media files must be deleted after the database lock is released")
if "AyuGramMediaArchive.moveOrphanReceivedArchive(" not in source:
    raise SystemExit("Receive archive cleanup must coordinate its directory rename with pending archive copies")
if "scheduleOrphanReceivedArchiveCleanup(accountID: accountID, mediaPaths: stored.1)" not in source:
    raise SystemExit("Receive-cache cleanup must be scheduled off the chat-load path")

received_cache_method = source.split("public static func cacheReceived(", 1)[1].split("public static func promoteReceivedToDeleted(", 1)[0]
if "for snapshot in scoped" not in received_cache_method or "existingByKey[key]" not in received_cache_method:
    raise SystemExit("Receive-cache snapshots must use the per-batch keyed lookup")
if received_cache_method.count("selectMessages(") != 1:
    raise SystemExit("Receive-cache must use one bounded SELECT per key batch, not per message")
if "SELECT cache_id AS fake_id" in received_cache_method:
    raise SystemExit("Per-message received_cache SELECT regressed into the Postbox update loop")
if "WITH requested(dialog_id, topic_id, message_id) AS (VALUES" not in received_cache_method:
    raise SystemExit("Receive-cache prefetch must use a bounded VALUES key table")
if "INNER JOIN received_cache AS cache ON cache.user_id=?" not in received_cache_method:
    raise SystemExit("Receive-cache prefetch must join keys through the account-scoped composite index")
if "cache.cache_id AS fake_id" not in received_cache_method:
    raise SystemExit("Receive-cache rows must alias cache_id to the shared history row decoder")
if 'joined(separator: " OR ")' in received_cache_method:
    raise SystemExit("Receive-cache prefetch must not regress to an OR chain that scans the account cache")
if "if !stored.1.isEmpty" not in received_cache_method:
    raise SystemExit("Empty receive-cache media cleanup must not schedule another database pass")
if "try trimReceived(database, userID: accountID)" not in received_cache_method:
    raise SystemExit("Receive-cache trimming must still run once after the complete batch")
print("PASS: receive-cache rows are prefetched in bounded key batches and upserted with one reusable SQLite statement.")
print("PASS: repeated per-message SELECTs and empty post-write cleanup database passes were removed.")

archive_cleanup = source.split("private static func historyRevisionDirectory(", 1)[1].split("private static func removeOrphanReceivedArchives(", 1)[0]
for marker in ('revisionName == "deleted"', 'revisionName.hasPrefix("edit-")', 'revisionName.hasPrefix("received-")'):
    if marker not in archive_cleanup:
        raise SystemExit(f"History media cleanup must preserve the scoped revision filter: {marker}")
if 'revisionName.hasPrefix("manual-")' in archive_cleanup:
    raise SystemExit("History cleanup must never match Manual Save revision folders")
for marker in (
    "saved.removedMediaPaths",
    "public static func clearDeletedForAccount",
    "public static func clearAll",
    "matches.compactMap(\\.mediaPath)",
):
    if marker not in source:
        raise SystemExit(f"History media cleanup coverage missing: {marker}")


def extract_swift_sql(body, anchor):
    anchor_index = body.index(anchor)
    opening = body.index('"""', anchor_index)
    closing = body.index('"""', opening + 3)
    return body[opening + 3:closing].strip()


def verify_deleted_history_retention_sql():
    # Execute the exact pruning statements emitted into AyuGramPostboxHistoryStore.swift.
    select_sql = extract_swift_sql(retention_body, "let paths = try prepare(database,")
    delete_sql = extract_swift_sql(retention_body, "let trim = try prepare(database,")
    maximum_entries_match = re.search(r"private static let maximumEntries = (\d+)", source)
    if maximum_entries_match is None:
        raise SystemExit("Could not read the edited-history limit from the generated Swift store")
    maximumEntries = int(maximum_entries_match.group(1))
    database = sqlite3.connect(":memory:")
    try:
        database.executescript("""
            CREATE TABLE history (
                fake_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                dialog_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                is_deleted INTEGER NOT NULL,
                media_path TEXT
            );
            CREATE INDEX history_edit_retention_lookup
            ON history(user_id, fake_id DESC)
            WHERE is_deleted=0;
            CREATE INDEX history_deleted_peer_range_lookup
            ON history(user_id, dialog_id, is_deleted, message_id);
        """)
        edited_rows = 5205
        deleted_rows = 5205
        database.executemany(
            "INSERT INTO history(user_id, dialog_id, message_id, is_deleted, media_path) VALUES (1, 100, ?, 0, ?)",
            ((index + 1, f"edit/{index}") for index in range(edited_rows)),
        )
        database.executemany(
            "INSERT INTO history(user_id, dialog_id, message_id, is_deleted, media_path) VALUES (1, 100, ?, 1, ?)",
            ((index + 1, f"deleted/{index}") for index in range(deleted_rows)),
        )
        database.executemany(
            "INSERT INTO history(user_id, dialog_id, message_id, is_deleted, media_path) VALUES (2, 100, ?, 1, ?)",
            ((index + 1, f"other-account/{index}") for index in range(11)),
        )
        database.execute(
            "INSERT INTO history(user_id, dialog_id, message_id, is_deleted, media_path) VALUES (1, 200, 7, 1, 'other-dialog/7')"
        )

        removed_media = database.execute(select_sql, (1, 1, maximumEntries)).fetchall()
        database.execute(delete_sql, (1, 1, maximumEntries))

        retained_edits = database.execute(
            "SELECT COUNT(*) FROM history WHERE user_id=1 AND is_deleted=0"
        ).fetchone()[0]
        retained_deleted = database.execute(
            "SELECT COUNT(*) FROM history WHERE user_id=1 AND dialog_id=100 AND is_deleted=1"
        ).fetchone()[0]
        retained_other_dialog = database.execute(
            "SELECT COUNT(*) FROM history WHERE user_id=1 AND dialog_id=200 AND is_deleted=1"
        ).fetchone()[0]
        retained_other_account = database.execute(
            "SELECT COUNT(*) FROM history WHERE user_id=2"
        ).fetchone()[0]
        oldest_deleted = database.execute(
            "SELECT media_path FROM history WHERE user_id=1 AND is_deleted=1 ORDER BY fake_id ASC LIMIT 1"
        ).fetchone()
        query_plan = database.execute(
            "EXPLAIN QUERY PLAN SELECT fake_id FROM history WHERE user_id=? AND is_deleted=0 ORDER BY fake_id DESC LIMIT ?",
            (1, maximumEntries),
        ).fetchall()

        if retained_edits != maximumEntries:
            raise SystemExit(f"Edited-history cap regression: expected {maximumEntries}, found {retained_edits}")
        if retained_deleted != deleted_rows or oldest_deleted != ("deleted/0",):
            raise SystemExit("Deleted-message retention regression: older deleted rows were evicted")
        if retained_other_dialog != 1:
            raise SystemExit("Deleted-message retention crossed dialog boundaries")
        if retained_other_account != 11:
            raise SystemExit("History retention crossed account boundaries")
        if len(removed_media) != edited_rows - maximumEntries or any(
            not path or not path[0].startswith("edit/") for path in removed_media
        ):
            raise SystemExit("Edited-media cleanup selected deleted-message media")
        if not any("history_edit_retention_lookup" in row[-1] for row in query_plan):
            raise SystemExit("Edited-history retention query did not use its partial index")

        deleted_ids_body = source.split("public static func deletedMessageIDs(", 1)[1].split("public static func filtered(", 1)[0]
        query_match = re.search(r'let statement = try prepare\(\s*database,\s*"([^"]+)"\s*\)', deleted_ids_body)
        if query_match is None:
            raise SystemExit("Could not extract the SQL used by deletedMessageIDs")
        deleted_ids_sql = query_match.group(1)
        deleted_ids = database.execute(deleted_ids_sql, (1, 100, 10)).fetchall()
        if deleted_ids != [(index,) for index in range(1, 11)]:
            raise SystemExit(f"Deleted-message range lookup leaked another dialog/account or wrong range: {deleted_ids}")
        id_query_plan = database.execute(
            "EXPLAIN QUERY PLAN " + deleted_ids_sql,
            (1, 100, 10),
        ).fetchall()
        if not any("history_deleted_peer_range_lookup" in row[-1] for row in id_query_plan):
            raise SystemExit("Deleted-message range lookup did not use its peer/range index")
    finally:
        database.close()


verify_deleted_history_retention_sql()

# This script runs after the Postbox retention patch and creates the SQLite API it
# calls. Check the final production UpdateMinAvailableMessage route here.
state_path = root / "submodules/TelegramCore/Sources/State/AccountStateManagementUtils.swift"
if not state_path.is_file():
    raise SystemExit(f"Missing Telegram state source for deleted-range integration: {state_path}")
state_text = state_path.read_text(encoding="utf-8")
min_available_start = state_text.find("case let .UpdateMinAvailableMessage(id):")
min_available_end = state_text.find("case let .UpdatePeerChatInclusion", min_available_start)
if min_available_start < 0 or min_available_end <= min_available_start:
    raise SystemExit("Could not locate the final UpdateMinAvailableMessage handler")
min_available_block = state_text[min_available_start:min_available_end]
for marker in (
    "AyuGramPostboxHistoryStore.deletedMessageIDs(",
    "deleteAvailableRange(nextMinimumId, retainedID - 1)",
    "deleteAvailableRange(nextMinimumId, id.id)",
    '"min-available-range-preserve"',
):
    if marker not in min_available_block:
        raise SystemExit(f"Deleted-message range retention integration missing: {marker}")
if "transaction.deleteMessagesInRange(peerId: id.peerId, namespace: id.namespace, minId: 1, maxId: id.id" in min_available_block:
    raise SystemExit("Unfiltered min-available range purge would remove AyuGram deleted-message rows")

print("PASS: UpdateMinAvailableMessage preserves archived deleted IDs while deleting the remaining range.")
print("PASS: 5,205 deleted rows survive the 5,000 edited-history cap; only older edited rows and their media are pruned.")
print("PASS: UpdateMinAvailableMessage lookup returns only deleted IDs for the requested account, peer and message-ID range.")
print("PASS: bounded History/receive media cleanup is restricted to deleted/edit/received revisions; Manual Save folders are excluded.")
print("PASS: deleted history and pre-delete receive cache now use account-scoped SQLCipher/SQLite with legacy Postbox migration.")
