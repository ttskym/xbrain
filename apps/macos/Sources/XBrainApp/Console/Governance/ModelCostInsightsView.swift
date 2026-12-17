import SwiftUI
import XBrainKit

public struct ModelCostInsightsView: View {
    @Bindable var state: AppState
    let days: Int

    @State private var ledger: LedgerResponse?
    @State private var showRetired: Bool = false
    @State private var loadError: String?

    public init(state: AppState, days: Int = 7) {
        self.state = state
        self.days = days
    }

    private var rows: [LedgerSummaryRow] { ledger?.summary ?? [] }
    private var totalCalls: Int { rows.reduce(0) { $0 + $1.calls } }
    private var okCalls: Int { rows.reduce(0) { $0 + $1.okCalls } }
    private var promptTokens: Int { rows.reduce(0) { $0 + $1.promptTokens } }
    private var completionTokens: Int { rows.reduce(0) { $0 + $1.completionTokens } }

    private var costByCurrency: [String: Double] {
        var out: [String: Double] = [:]
        for r in rows { out[r.currency, default: 0] += r.totalCostLocal }
        return out
    }

    private func calls(of kind: XBrainFormatters.BillingKind) -> Int {
        rows.filter { XBrainFormatters.billingKind($0.provider) == kind }.reduce(0) { $0 + $1.calls }
    }

    private var windowLabel: String { days == 1 ? "24h" : "\(days)d" }

    public var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: DesignTokens.Spacing.md) {
                if let orch = ledger?.orchestrator {
                    orchestratorBox(orch)
                }

                if rows.isEmpty {
                    Text(loadError ?? state.t("cost.no_data"))
                        .font(.callout)
                        .foregroundStyle(.secondary)
                        .padding(.vertical, 20)
                } else {
                    summaryCards
                    breakdownBox
                    tableBox
                }
            }
            .frame(maxWidth: DesignTokens.Editorial.readerWideMaxWidth, alignment: .leading)
            .padding(DesignTokens.Spacing.lg)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .background(DesignTokens.Surface.canvas)
        .task { await load() }
        .onChange(of: days) { _, _ in Task { await load() } }
        .onChange(of: state.silentRefreshTick) { _, _ in Task { await load() } }
    }

    private func orchestratorBox(_ orch: OrchestratorMetrics) -> some View {
        let maxCalls = max(1, orch.dailyMaxCalls)
        let quotaFrac = min(1.0, Double(orch.dailyCalls) / Double(maxCalls))
        return SurfaceCard(padding: 12) {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 8) {
                    Text(state.t("cost.orchestrator.title"))
                        .font(.callout.weight(.semibold))
                    Text("\(orch.windowCalls) · \(XBrainFormatters.formatCurrency(orch.totalCostUSD, currency: "USD"))")
                        .font(.caption.monospacedDigit())
                        .foregroundStyle(.secondary)
                    Spacer()
                    if orch.quotaSkippedCalls > 0 {
                        Text("\(state.t("cost.orchestrator.quota_skips")) \(orch.quotaSkippedCalls)")
                            .font(.caption2.monospacedDigit())
                            .foregroundStyle(.orange)
                    }
                    Text("\(state.t("cost.orchestrator.quota")) \(orch.dailyCalls)/\(orch.dailyMaxCalls)")
                        .font(.caption.monospacedDigit().weight(.medium))
                        .foregroundStyle(quotaFrac > 0.85 ? .orange : .secondary)
                }
                ProgressView(value: quotaFrac)
                    .tint(quotaFrac > 0.85 ? .orange : .accentColor)

                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        channelChip(state.t("cost.orchestrator.ch_memories"), count: orch.channelHits["memories"] ?? 0, color: .blue)
                        channelChip(state.t("cost.orchestrator.ch_truths"), count: orch.channelHits["truth_candidates"] ?? 0, color: .orange)
                        channelChip(state.t("cost.orchestrator.ch_l0"), count: orch.channelHits["short_term_updates"] ?? 0, color: .teal)
                        channelChip(state.t("cost.orchestrator.ch_docs"), count: orch.channelHits["ingested_docs"] ?? 0, color: .purple)
                        channelChip(state.t("cost.orchestrator.ch_skipped"), count: orch.channelHits["skipped_triage"] ?? 0, color: .secondary)
                    }
                }
            }
        }
    }

    private func channelChip(_ label: String, count: Int, color: Color) -> some View {
        HStack(spacing: 4) {
            Text(label).font(.caption2).foregroundStyle(.secondary)
            Text("\(count)").font(.caption2.monospacedDigit().bold()).foregroundStyle(color)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 3)
        .background(color.opacity(0.1))
        .clipShape(Capsule())
    }

    private var summaryCards: some View {
        let rate = totalCalls > 0 ? Double(okCalls) / Double(totalCalls) * 100 : 0
        let plan = totalCalls > 0 ? Double(calls(of: .plan)) / Double(totalCalls) * 100 : 0
        return HStack(spacing: 12) {
            card(state.t("cost.total"), value: XBrainFormatters.formatCostSummary(byCurrency: costByCurrency, fallbackUSD: 0))
            card(state.t("cost.calls"), value: "\(totalCalls)", sub: "\(state.t("cost.success_rate")) \(String(format: "%.1f%%", rate))", subColor: rate >= 95 ? .green : .orange)
            card(state.t("cost.tokens"), value: "\(XBrainFormatters.formatTokens(promptTokens)) / \(XBrainFormatters.formatTokens(completionTokens))")
            card(state.t("cost.plan_share"), value: String(format: "%.0f%%", plan), sub: state.t("cost.plan_share_hint"))
        }
    }

    private func card(_ title: String, value: String, sub: String? = nil, subColor: Color = .secondary) -> some View {
        SurfaceCard(padding: 12) {
            VStack(alignment: .leading, spacing: 4) {
                Text(title).font(.caption).foregroundStyle(.secondary)
                Text(value).font(.title3.bold().monospacedDigit()).lineLimit(1).minimumScaleFactor(0.7)
                Text(sub ?? " ").font(.caption2).foregroundStyle(subColor).lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var breakdownBox: some View {
        let kinds: [(XBrainFormatters.BillingKind, Color)] = [(.plan, .blue), (.metered, .orange), (.quota, .purple)]
        return SurfaceCard(title: state.t("cost.breakdown")) {
            VStack(alignment: .leading, spacing: 8) {
                GeometryReader { geo in
                    HStack(spacing: 0) {
                        ForEach(kinds, id: \.0) { kind, color in
                            let n = calls(of: kind)
                            if n > 0 { color.frame(width: geo.size.width * CGFloat(n) / CGFloat(max(totalCalls, 1))) }
                        }
                    }.clipShape(RoundedRectangle(cornerRadius: 4))
                }
                .frame(height: 8)
                .background(Color.primary.opacity(0.08).clipShape(RoundedRectangle(cornerRadius: 4)))

                HStack(spacing: 16) {
                    ForEach(kinds, id: \.0) { kind, color in
                        HStack(spacing: 5) {
                            Circle().fill(color).frame(width: 7, height: 7)
                            Text("\(XBrainFormatters.billingTitle(kind, lang: state.language)) \(calls(of: kind))")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private func isRetired(_ row: LedgerSummaryRow) -> Bool {
        !row.isActive || XBrainFormatters.providerInfo(row.provider, lang: state.language).isLegacy
    }

    private var tableBox: some View {
        let retiredCount = rows.filter(isRetired).count
        let visible = showRetired ? rows : rows.filter { !isRetired($0) }
        return SurfaceCard {
            VStack(spacing: 6) {
                HStack {
                    Text("\(state.t("cost.table_title")) (\(windowLabel))").font(.headline)
                    Spacer()
                    if retiredCount > 0 {
                        Toggle("\(state.t("health.ledger.show_retired")) (\(retiredCount))", isOn: $showRetired)
                            .toggleStyle(.checkbox).font(.caption)
                    }
                }
                HStack(spacing: 8) {
                    Text(state.t("health.ledger.col_model")).frame(maxWidth: .infinity, alignment: .leading)
                    Text(state.t("cost.col_billing")).frame(width: 60, alignment: .center)
                    Text(state.t("health.ledger.col_calls")).frame(width: 78, alignment: .trailing)
                    Text(state.t("health.ledger.col_tokens")).frame(width: 130, alignment: .trailing)
                    Text(state.t("health.ledger.col_cost")).frame(width: 90, alignment: .trailing)
                }.font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
                Divider()
                ForEach(visible) { row in
                    let pInfo = XBrainFormatters.providerInfo(row.provider, lang: state.language)
                    HStack(spacing: 8) {
                        HStack(spacing: 6) {
                            Text(pInfo.title).font(.callout.weight(.medium))
                            Text(row.model).font(.caption.monospaced()).foregroundStyle(.secondary)
                        }.frame(maxWidth: .infinity, alignment: .leading)
                        Text(XBrainFormatters.billingTitle(XBrainFormatters.billingKind(row.provider), lang: state.language))
                            .font(.caption2).frame(width: 60, alignment: .center)
                        Text("\(row.calls)").font(.system(.caption, design: .monospaced)).frame(width: 78, alignment: .trailing)
                        Text(XBrainFormatters.formatTokenPair(prompt: row.promptTokens, completion: row.completionTokens))
                            .font(.system(.caption, design: .monospaced)).foregroundStyle(.secondary).frame(width: 130, alignment: .trailing)
                        Text(XBrainFormatters.formatCurrency(row.totalCostLocal, currency: row.currency))
                            .font(.system(.caption, design: .monospaced)).frame(width: 90, alignment: .trailing)
                    }.opacity(isRetired(row) ? 0.72 : 1.0)
                    Divider()
                }
            }
        }
    }

    private func load() async {
        do {
            ledger = try await state.apiClient.fetchLedger(days: days)
            loadError = nil
        } catch { loadError = error.localizedDescription }
    }
}
