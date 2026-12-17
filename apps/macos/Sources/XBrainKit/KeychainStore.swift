import Foundation
import Security

public protocol SecretStoreProtocol: Sendable {
    func loadSecret(account: String) -> String
    func saveSecret(_ value: String, account: String)
}

public final class InMemorySecretStore: SecretStoreProtocol, @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [String: String] = [:]

    public init() {}

    public func loadSecret(account: String) -> String {
        lock.lock()
        defer { lock.unlock() }
        return storage[account] ?? ""
    }

    public func saveSecret(_ value: String, account: String) {
        lock.lock()
        defer { lock.unlock() }
        if value.isEmpty {
            storage.removeValue(forKey: account)
        } else {
            storage[account] = value
        }
    }
}

public final class MacKeychainStore: SecretStoreProtocol, @unchecked Sendable {
    private let service: String
    private let fallbackServices: [String]

    public init(
        service: String = "dev.xbrain.macos",
        fallbackServices: [String] = ["dev.homebrain.macos"]
    ) {
        self.service = service
        self.fallbackServices = fallbackServices.filter { $0 != service }
    }

    public func loadSecret(account: String) -> String {
        if let current = readSecret(service: service, account: account), !current.isEmpty {
            return current
        }
        for legacy in fallbackServices {
            if let migrated = readSecret(service: legacy, account: account), !migrated.isEmpty {
                saveSecret(migrated, account: account)
                return migrated
            }
        }
        return ""
    }

    public func saveSecret(_ value: String, account: String) {
        deleteSecret(service: service, account: account)
        if value.isEmpty {
            for legacy in fallbackServices {
                deleteSecret(service: legacy, account: account)
            }
            return
        }
        guard let data = value.data(using: .utf8) else {
            return
        }
        let addQuery: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecValueData as String: data,
        ]
        SecItemAdd(addQuery as CFDictionary, nil)
    }

    private func readSecret(service: String, account: String) -> String? {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        guard status == errSecSuccess, let data = item as? Data else {
            return nil
        }
        return String(data: data, encoding: .utf8)
    }

    private func deleteSecret(service: String, account: String) {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(query as CFDictionary)
    }
}

public enum LegacyDefaultsMigrator {
    public static let migrationMarkerKey = "xb_migrated_from_homebrain_v1"
    public static let keyMapping: [(old: String, new: String)] = [
        ("hb_server_url", "xb_server_url"),
        ("hb_scanner_path", "xb_scanner_path"),
        ("hb_language", "xb_language"),
        ("hb_hotkey_preset", "xb_hotkey_preset"),
    ]

    public static func migrateIfNeeded(
        target: UserDefaults = .standard,
        legacySuiteName: String? = "dev.homebrain.macos"
    ) {
        guard !target.bool(forKey: migrationMarkerKey) else { return }
        let legacyDefaults = legacySuiteName.flatMap { UserDefaults(suiteName: $0) }
        for (oldKey, newKey) in keyMapping {
            if target.object(forKey: newKey) != nil {
                continue
            }
            if let existing = target.string(forKey: oldKey) {
                target.set(existing, forKey: newKey)
            } else if let legacyVal = legacyDefaults?.string(forKey: oldKey) {
                target.set(legacyVal, forKey: newKey)
            }
        }
        target.set(true, forKey: migrationMarkerKey)
    }
}
