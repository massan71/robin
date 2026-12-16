import Foundation
import Security
import SwiftUI

enum Keychain {
    private static let service = "local.robin.mac.apikeys"

    static func get(_ account: String) -> String? {
        let q: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne,
        ]
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess,
              let data = out as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    static func set(_ account: String, _ value: String) {
        let base: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: account,
        ]
        SecItemDelete(base as CFDictionary)
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        var add = base
        add[kSecValueData as String] = Data(trimmed.utf8)
        add[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlocked
        SecItemAdd(add as CFDictionary, nil)
    }
}

enum AppSettings {
    static let apiKeyNames = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY",
                              "MISTRAL_API_KEY", "OPENROUTER_API_KEY"]
    static let apiKeyLabels = ["OpenAI", "Anthropic", "Google Gemini", "Mistral", "OpenRouter"]
    static let ollamaKeyName = "OLLAMA_API_KEY"
    /// Every secret kept in the Keychain and handed to Robin.
    static var secretNames: [String] { apiKeyNames + [ollamaKeyName] }

    static var hasAnyProvider: Bool {
        if secretNames.contains(where: { !(Keychain.get($0) ?? "").isEmpty }) { return true }
        if !(UserDefaults.standard.string(forKey: "ollamaBaseURL") ?? "").isEmpty { return true }
        let extra = extraEnvironment
        return extra["CUSTOM_API_BASE_URL"] != nil || extra["LLAMA_CPP_BASE_URL"] != nil
    }

    static let defaultOllama = "http://127.0.0.1:11434"

    static var ollamaBaseURL: String {
        let v = UserDefaults.standard.string(forKey: "ollamaBaseURL") ?? ""
        return v.isEmpty ? defaultOllama : v
    }

    /// KEY=VALUE lines for any other Robin setting (see .env.example).
    static var extraEnvironment: [String: String] {
        let text = UserDefaults.standard.string(forKey: "extraEnvironment") ?? ""
        var out: [String: String] = [:]
        for raw in text.split(whereSeparator: \.isNewline) {
            let line = raw.trimmingCharacters(in: .whitespaces)
            guard !line.isEmpty, !line.hasPrefix("#"), let eq = line.firstIndex(of: "=") else { continue }
            let k = line[..<eq].trimmingCharacters(in: .whitespaces)
            let v = line[line.index(after: eq)...].trimmingCharacters(in: .whitespaces)
            if !k.isEmpty { out[k] = v }
        }
        return out
    }
}

struct SettingsView: View {
    @EnvironmentObject var backend: Backend
    @State private var keys: [String] = AppSettings.apiKeyNames.map { Keychain.get($0) ?? "" }
    @State private var ollamaKey: String = Keychain.get(AppSettings.ollamaKeyName) ?? ""
    @AppStorage("ollamaBaseURL") private var ollama = ""
    @AppStorage("extraEnvironment") private var extra = ""
    @State private var saved = false

    var body: some View {
        Form {
            Section {
                ForEach(AppSettings.apiKeyNames.indices, id: \.self) { i in
                    SecureField(AppSettings.apiKeyLabels[i], text: $keys[i], prompt: Text(AppSettings.apiKeyNames[i]))
                }
            } header: {
                Text("API keys")
            } footer: {
                Text("One key is enough. Keys are stored in your Keychain and passed only to Robin.")
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section {
                TextField("Ollama URL", text: $ollama, prompt: Text(AppSettings.defaultOllama))
                SecureField("Ollama API key", text: $ollamaKey, prompt: Text("Optional"))
            } header: {
                Text("Ollama")
            } footer: {
                Text("Leave the key empty for a local Ollama. For Ollama Cloud, set the URL to https://ollama.com and add a key from ollama.com/settings/keys.")
                    .font(.caption).foregroundStyle(.secondary)
            }

            Section {
                TextEditor(text: $extra)
                    .font(.system(.body, design: .monospaced))
                    .frame(minHeight: 80)
            } header: {
                Text("Other settings")
            } footer: {
                Text("One KEY=VALUE per line, e.g. ROBIN_DEFAULT_THREADS=8 or CUSTOM_API_BASE_URL=http://127.0.0.1:1234/v1")
                    .font(.caption).foregroundStyle(.secondary)
            }

            HStack {
                if saved { Text("Saved. Robin restarted.").foregroundStyle(.secondary) }
                Spacer()
                Button("Save & Restart Robin") {
                    for (i, name) in AppSettings.apiKeyNames.enumerated() { Keychain.set(name, keys[i]) }
                    Keychain.set(AppSettings.ollamaKeyName, ollamaKey)
                    backend.restartRobin()
                    saved = true
                }
                .keyboardShortcut(.defaultAction)
            }
        }
        .formStyle(.grouped)
        .frame(width: 520, height: 700)
        .padding(.vertical, 8)
    }
}
