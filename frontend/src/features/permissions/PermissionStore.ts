import { useSyncExternalStore } from 'react';
import type { PermissionRequestData } from '../../protocol/websocket';

export interface PermissionGatewayState {
  pendingRequests: PermissionRequestData[];
  currentRequest: PermissionRequestData | null;
  historyRequests: PermissionRequestData[];
  modalOpen: boolean;
  decisionErrors: Record<string, string>;
}

export interface PermissionGatewayStore extends PermissionGatewayState {
  setPendingRequests: (requests: PermissionRequestData[]) => void;
  addRequest: (request: PermissionRequestData) => void;
  updateRequest: (request: PermissionRequestData) => void;
  setCurrentRequest: (request: PermissionRequestData | null) => void;
  setModalOpen: (open: boolean) => void;
  removeRequest: (requestId: string) => void;
  markApproved: (requestId: string, request?: PermissionRequestData) => void;
  markDenied: (requestId: string, request?: PermissionRequestData) => void;
  markExpired: (requestId: string) => void;
  markDecisionFailed: (requestId: string, error: string) => void;
  clearDecisionError: (requestId: string) => void;
}

type Listener = () => void;

const TERMINAL_PERMISSION_STATUSES = new Set([
  'APPROVED',
  'DENIED',
  'EXPIRED',
  'EXECUTED',
  'CONSUMED',
  'FAILED',
  'BLOCKED_BY_POLICY',
]);

class PermissionStoreManager {
  private state: PermissionGatewayState = {
    pendingRequests: [],
    currentRequest: null,
    historyRequests: [],
    modalOpen: false,
    decisionErrors: {},
  };

  private listeners = new Set<Listener>();

  public subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  public getSnapshot = (): PermissionGatewayState => {
    return this.state;
  };

  private notify() {
    this.listeners.forEach((l) => l());
  }

  public getState(): PermissionGatewayStore {
    return {
      ...this.state,
      setPendingRequests: this.setPendingRequests,
      addRequest: this.addRequest,
      updateRequest: this.updateRequest,
      setCurrentRequest: this.setCurrentRequest,
      setModalOpen: this.setModalOpen,
      removeRequest: this.removeRequest,
      markApproved: this.markApproved,
      markDenied: this.markDenied,
      markExpired: this.markExpired,
      markDecisionFailed: this.markDecisionFailed,
      clearDecisionError: this.clearDecisionError,
    };
  }

  private isStaleComparedToHistory(request: PermissionRequestData): boolean {
    const prev = this.state.historyRequests.find((h) => h.request_id === request.request_id);
    if (!prev) return false;
    const prevTerminal = TERMINAL_PERMISSION_STATUSES.has(String(prev.status || '').toUpperCase());
    const incomingTerminal = TERMINAL_PERMISSION_STATUSES.has(String(request.status || '').toUpperCase());
    if (prevTerminal && !incomingTerminal) {
      return true;
    }
    const prevTs = Number(prev.decided_at || prev.created_at || 0);
    const incTs = Number(request.decided_at || request.created_at || 0);
    return prevTs > 0 && incTs > 0 && incTs < prevTs;
  }

  public setPendingRequests = (requests: PermissionRequestData[]) => {
    const deduped: PermissionRequestData[] = [];
    const seen = new Set<string>();
    for (const req of requests) {
      if (!req?.request_id || seen.has(req.request_id)) continue;
      seen.add(req.request_id);
      deduped.push(req);
    }
    const activeIds = new Set(deduped.map((r) => r.request_id));
    const prunedErrors: Record<string, string> = {};
    for (const [k, v] of Object.entries(this.state.decisionErrors)) {
      if (activeIds.has(k)) prunedErrors[k] = v;
    }
    const preservedCurrent =
      this.state.currentRequest && activeIds.has(this.state.currentRequest.request_id)
        ? deduped.find((r) => r.request_id === this.state.currentRequest!.request_id) || deduped[0] || null
        : deduped.length > 0
        ? deduped[0]
        : null;
    this.state = {
      ...this.state,
      pendingRequests: deduped,
      currentRequest: preservedCurrent,
      modalOpen: deduped.length > 0,
      decisionErrors: prunedErrors,
    };
    this.notify();
  };

  public addRequest = (request: PermissionRequestData) => {
    if (!request?.request_id || !request.tool_name) return;
    if (this.isStaleComparedToHistory(request)) return;
    const exists = this.state.pendingRequests.some((r) => r.request_id === request.request_id);
    if (exists) {
      this.state = {
        ...this.state,
        pendingRequests: this.state.pendingRequests.map((r) =>
          r.request_id === request.request_id ? request : r
        ),
        currentRequest:
          this.state.currentRequest?.request_id === request.request_id
            ? request
            : this.state.currentRequest,
      };
    } else {
      const updated = [...this.state.pendingRequests, request];
      this.state = {
        ...this.state,
        pendingRequests: updated,
        currentRequest: this.state.currentRequest || request,
        modalOpen: true,
      };
    }
    this.notify();
  };

  public updateRequest = (request: PermissionRequestData) => {
    this.state = {
      ...this.state,
      pendingRequests: this.state.pendingRequests.map((r) =>
        r.request_id === request.request_id ? request : r
      ),
      currentRequest:
        this.state.currentRequest?.request_id === request.request_id
          ? request
          : this.state.currentRequest,
    };
    this.notify();
  };

  public setCurrentRequest = (request: PermissionRequestData | null) => {
    this.state = {
      ...this.state,
      currentRequest: request,
      modalOpen: request !== null,
    };
    this.notify();
  };

  public setModalOpen = (open: boolean) => {
    this.state = {
      ...this.state,
      modalOpen: open,
    };
    this.notify();
  };

  public removeRequest = (requestId: string) => {
    const remaining = this.state.pendingRequests.filter((r) => r.request_id !== requestId);
    this.state = {
      ...this.state,
      pendingRequests: remaining,
      currentRequest: remaining.length > 0 ? remaining[0] : null,
      modalOpen: remaining.length > 0,
    };
    this.notify();
  };

  private pushHistory = (entry: PermissionRequestData): PermissionRequestData[] => [
    entry,
    ...this.state.historyRequests.filter((h) => h.request_id !== entry.request_id),
  ];

  private clearErrorKey = (requestId: string): Record<string, string> => {
    if (!(requestId in this.state.decisionErrors)) {
      return this.state.decisionErrors;
    }
    const next = { ...this.state.decisionErrors };
    delete next[requestId];
    return next;
  };

  public markApproved = (requestId: string, updatedRequest?: PermissionRequestData) => {
    const existing = this.state.pendingRequests.find((r) => r.request_id === requestId);
    const target = updatedRequest || existing;
    const remaining = this.state.pendingRequests.filter((r) => r.request_id !== requestId);
    const entry = target
      ? { ...target, status: (updatedRequest?.status || 'APPROVED') as PermissionRequestData['status'], decided_at: target.decided_at ?? Date.now() / 1000 }
      : undefined;
    this.state = {
      ...this.state,
      pendingRequests: remaining,
      currentRequest: remaining.length > 0 ? remaining[0] : null,
      modalOpen: remaining.length > 0,
      historyRequests: entry ? this.pushHistory(entry) : this.state.historyRequests,
      decisionErrors: this.clearErrorKey(requestId),
    };
    this.notify();
  };

  public markDenied = (requestId: string, updatedRequest?: PermissionRequestData) => {
    const existing = this.state.pendingRequests.find((r) => r.request_id === requestId);
    const target = updatedRequest || existing;
    const remaining = this.state.pendingRequests.filter((r) => r.request_id !== requestId);
    const entry = target
      ? { ...target, status: (updatedRequest?.status || 'DENIED') as PermissionRequestData['status'], decided_at: target.decided_at ?? Date.now() / 1000 }
      : undefined;
    this.state = {
      ...this.state,
      pendingRequests: remaining,
      currentRequest: remaining.length > 0 ? remaining[0] : null,
      modalOpen: remaining.length > 0,
      historyRequests: entry ? this.pushHistory(entry) : this.state.historyRequests,
      decisionErrors: this.clearErrorKey(requestId),
    };
    this.notify();
  };

  public markExpired = (requestId: string) => {
    const existing = this.state.pendingRequests.find((r) => r.request_id === requestId);
    const remaining = this.state.pendingRequests.filter((r) => r.request_id !== requestId);
    const entry = existing
      ? { ...existing, status: 'EXPIRED' as const, decided_at: Date.now() / 1000 }
      : undefined;
    this.state = {
      ...this.state,
      pendingRequests: remaining,
      currentRequest: remaining.length > 0 ? remaining[0] : null,
      modalOpen: remaining.length > 0,
      historyRequests: entry ? this.pushHistory(entry) : this.state.historyRequests,
      decisionErrors: this.clearErrorKey(requestId),
    };
    this.notify();
  };

  public markDecisionFailed = (requestId: string, error: string) => {
    this.state = {
      ...this.state,
      decisionErrors: {
        ...this.state.decisionErrors,
        [requestId]: error,
      },
    };
    this.notify();
  };

  public clearDecisionError = (requestId: string) => {
    if (!(requestId in this.state.decisionErrors)) return;
    this.state = {
      ...this.state,
      decisionErrors: this.clearErrorKey(requestId),
    };
    this.notify();
  };
}

export const permissionStore = new PermissionStoreManager();

export function usePermissionStore(): PermissionGatewayStore {
  const state = useSyncExternalStore(permissionStore.subscribe, permissionStore.getSnapshot);
  return {
    ...state,
    setPendingRequests: permissionStore.setPendingRequests,
    addRequest: permissionStore.addRequest,
    updateRequest: permissionStore.updateRequest,
    setCurrentRequest: permissionStore.setCurrentRequest,
    setModalOpen: permissionStore.setModalOpen,
    removeRequest: permissionStore.removeRequest,
    markApproved: permissionStore.markApproved,
    markDenied: permissionStore.markDenied,
    markExpired: permissionStore.markExpired,
    markDecisionFailed: permissionStore.markDecisionFailed,
    clearDecisionError: permissionStore.clearDecisionError,
  };
}

usePermissionStore.getState = () => permissionStore.getState();

if (typeof window !== 'undefined') {
  (window as any).__JARVIS_PERMISSION_STORE__ = permissionStore;
}
