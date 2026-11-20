import { RH_PROJECT_ID, scientificProject } from './scientific-project.js'
import {
  createMissionNotification,
  type AgentCommunicationsNotification,
  type MissionNotificationSink,
} from './agent-communications.js'
import type { JsonObject } from './mission-bridge.js'
import {
  attentionOperationId,
  currentOwnerReference,
  missionContinuationFromReconstruction,
  missionIsEffective,
  openCandidateA1FromSemanticResult,
  openCandidateA1References,
  requireAdmittedResult,
  uniqueOwnerDelta,
} from './mission-host.js'

type Diagnostic = (fields: Readonly<Record<string, unknown>>) => void

/**
 * The existing optional, credentialless owner-attention lane. These projections
 * never direct research, change its outcome, or submit a provider request.
 */
export class ParticipantNotifications {
  private readonly admitted = new Set<string>()

  constructor(
    private readonly missionId: string,
    private readonly sink: MissionNotificationSink | null,
    private readonly diagnostic: Diagnostic = fields => {
      process.stderr.write(`${JSON.stringify(fields)}\n`)
    },
    private readonly projectId: string = RH_PROJECT_ID,
  ) {}

  private log(fields: Readonly<Record<string, unknown>>): void {
    // Even a diagnostic transport failure must not rewrite a scientific result.
    try { this.diagnostic({ subsystem: 'agent_communications', ...fields }) } catch { /* notification-only */ }
  }

  private project(name: string, action: () => void): void {
    if (this.sink === null) return
    try { action() }
    catch {
      this.log({ status: 'warning', event: 'notification_projection_failed', projection: name, error_type: 'Error' })
    }
  }

  private publish(notification: AgentCommunicationsNotification): void {
    if (this.sink === null || this.admitted.has(notification.operationId)) return
    try {
      const result = this.sink.admit(notification)
      if (result.operationId !== notification.operationId || result.disposition !== 'admitted') {
        throw new Error('Notification outbox returned a different admission')
      }
      this.admitted.add(notification.operationId)
      this.log({ status: 'info', event: 'notification_outbox_admitted', operation_id: notification.operationId,
        notification_reason: notification.reason, provider_effect_submitted: false })
    } catch {
      this.log({ status: 'warning', event: 'notification_outbox_admission_failed',
        notification_reason: notification.reason, error_type: 'Error' })
    }
  }

  private candidate(attention: ReturnType<typeof openCandidateA1References>[number]): void {
    const reference = attention.candidateReference
    const candidateId = String(reference.identity)
    const revision = Number(reference.revision)
    const digest = String(reference.payload_sha256)
    // Preserve the existing stable event identity and exact nonmathematical body.
    this.publish(createMissionNotification(
      attentionOperationId('candidate-a1', this.missionId, candidateId, revision, digest,
        attention.disposition, attention.retrievalHandle),
      'critical', `${scientificProject(this.projectId).shortName} Candidate A1 requires review`,
      `Mission ${this.missionId} preserved OPEN Candidate A1 ${candidateId}@${revision}; digest=${digest}; disposition=${attention.disposition}; retrieval_handle=${attention.retrievalHandle}. This notice contains no proof bytes; independent reconstruction and adversarial falsification are required.`,
    ))
  }

  /** Call with actual Core reconstruction, never agent prose or native completion. */
  observeScientificState(reconstruction: JsonObject): void {
    this.project('open_candidate_a1_reconstruction', () => {
      for (const attention of openCandidateA1References(reconstruction, this.projectId)) this.candidate(attention)
    })
  }

  /** Call after retaining the actual complete response from the scientific owner. */
  observeSemanticResult(result: JsonObject): void {
    this.project('open_candidate_a1_result', () => {
      const attention = openCandidateA1FromSemanticResult(result, this.projectId)
      if (attention !== null) this.candidate(attention)
    })
  }

  /** A persisted quota restriction, not a guess from elapsed model-service time. */
  usageSuspended(pauseOperationId: string): void {
    this.project('usage_suspension', () => this.publish(createMissionNotification(
      attentionOperationId('participant-usage-suspended', this.missionId, pauseOperationId),
      'critical', `${scientificProject(this.projectId).shortName} Mission usage suspended`,
      `Mission ${this.missionId} recorded usage suspension ${pauseOperationId} without abandoning its retained work. Ordinary continuation uses fresh capacity on the same selected account after recovery is ready; any deliberate pause remains effective.`,
    )))
  }

  /** Only after the Host actually honors the shared owner's semantic stop. */
  semanticStop(reconstruction: JsonObject): void {
    this.project('semantic_stop', () => {
      if (!missionIsEffective(reconstruction)) {
        const reference = currentOwnerReference(reconstruction, 'mission')
        const summary = uniqueOwnerDelta(reconstruction, 'mission').summary as JsonObject
        const lifecycle = String(summary.lifecycle)
        this.publish(createMissionNotification(
          attentionOperationId('participant-abnormal-closeout', this.missionId,
            String(reference.identity), String(reference.revision), lifecycle),
          'critical', `${scientificProject(this.projectId).shortName} Mission stopped abnormally`,
          `Mission ${this.missionId} stopped because Mission owner revision ${String(reference.revision)} is ${lifecycle} and ineffective; inspect retained participant custody and owner state.`,
        ))
        return
      }
      if (missionContinuationFromReconstruction(reconstruction) !== 'closeout') return
      const admitted = requireAdmittedResult(reconstruction.admitted_result, this.missionId, this.projectId)
      if (admitted === null) throw new Error('Closeout has no canonical admitted result')
      const reference = currentOwnerReference(reconstruction, 'strategy')
      const admission = admitted.admission_decision_ref as JsonObject
      this.publish(createMissionNotification(
        attentionOperationId('participant-strategy-closeout', this.missionId,
          String(reference.identity), String(reference.revision), String(admission.decision_id)),
        'completed', `${scientificProject(this.projectId).shortName} Mission requested completion`,
        `Mission ${this.missionId} completed its canonical-result Strategy closeout at revision ${String(reference.revision)}; the already-committed admitted result, not this downstream coordination reaction, carries canonical mathematical authority.`,
      ))
    })
  }

  /** Supply the actual retained failure identity, so repeated reporting is one event. */
  hostFailure(operationId: string, error: unknown): void {
    this.project('host_failure', () => this.publish(createMissionNotification(
      attentionOperationId('participant-host-failure', this.missionId, operationId),
      'critical', `${scientificProject(this.projectId).shortName} Mission Host failed`,
      `Mission ${this.missionId} encountered a ${error instanceof Error ? 'Error' : 'UnknownError'} failure; inspect retained participant custody and owner state before resuming.`,
    )))
  }
}
