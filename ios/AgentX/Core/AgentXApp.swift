import SwiftUI

@main
@MainActor
struct AgentXApp: App {
    @Environment(\.scenePhase) private var phase
    @StateObject private var store: AgentStore

    init() {
        #if DEBUG && targetEnvironment(simulator)
        if ProcessInfo.processInfo.arguments.contains("-AgentXPreview") {
            _store = StateObject(wrappedValue: AgentStore.preview(AgentXPreview.snapshots))
            return
        }
        #endif
        let live = AgentStore()
        _store = StateObject(wrappedValue: live)
        AgentAlerts.install(on: live)
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(store)
                .onOpenURL { url in
                    VoiceShortcutController.handle(url)
                }
        }
        .onChange(of: phase, initial: true) { _, next in
            if next == .active { store.start() }
            if next == .background { store.pause() }
        }
        .backgroundTask(.appRefresh(AgentStore.refreshIdentifier)) {
            await store.backgroundRefresh()
        }
    }
}
