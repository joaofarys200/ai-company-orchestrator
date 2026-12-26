import { useSyncExternalStore } from 'react';
import type { WorkflowDefinition } from '../workflows/types';
import {
  resolveDomainFromTab,
  type UnifiedDomain,
  type UnifiedTabType,
} from './unifiedNavigation.ts';

export type WorkflowStudioSection = 'library' | 'builder' | 'monitor';

export interface WorkflowDraftSnapshot {
  workflowId: string;
  definition: WorkflowDefinition;
  dirty: boolean;
}

export interface WorkspaceNavigationState {
  activeTab: UnifiedTabType;
  lastTabByDomain: Partial<Record<UnifiedDomain, UnifiedTabType>>;
  scrollByView: Record<string, number>;
  workflowSection: WorkflowStudioSection;
  workflowSelectedId: string | null;
  workflowSelectedNodeKey: string | null;
  workflowSelectedRunId: string | null;
  workflowDraft: WorkflowDraftSnapshot | null;
}

const DOMAIN_DEFAULT_TAB: Record<UnifiedDomain, UnifiedTabType> = {
  dashboard: 'dashboard',
  study: 'study',
  project: 'files',
  swarm: 'swarms',
  proactive: 'proactive',
  mcp: 'mcp',
  computer: 'computer',
  obsidian: 'knowledge',
  workflow: 'workflows',
  missions: 'mission_control',
  sentinel: 'sentinel',
};

const VALID_TABS_BY_DOMAIN: Record<UnifiedDomain, ReadonlySet<UnifiedTabType>> = {
  dashboard: new Set<UnifiedTabType>(['dashboard']),
  study: new Set<UnifiedTabType>(['study', 'lectures']),
  project: new Set<UnifiedTabType>([
    'files',
    'architecture',
    'kanban',
    'coding',
    'preview',
    'terminal',
  ]),
  swarm: new Set<UnifiedTabType>(['swarms']),
  proactive: new Set<UnifiedTabType>(['proactive']),
  mcp: new Set<UnifiedTabType>(['mcp']),
  computer: new Set<UnifiedTabType>(['computer']),
  obsidian: new Set<UnifiedTabType>(['knowledge', 'rules']),
  workflow: new Set<UnifiedTabType>(['workflows']),
  missions: new Set<UnifiedTabType>(['mission_control', 'planner', 'debates']),
  sentinel: new Set<UnifiedTabType>(['sentinel']),
};

export function resolveTabForDomain(
  domain: UnifiedDomain,
  lastTabByDomain: Partial<Record<UnifiedDomain, UnifiedTabType>>,
  currentTab?: UnifiedTabType
): UnifiedTabType {
  const validSet = VALID_TABS_BY_DOMAIN[domain];
  if (currentTab && validSet.has(currentTab)) {
    return currentTab;
  }
  const remembered = lastTabByDomain[domain];
  if (remembered && validSet.has(remembered)) {
    return remembered;
  }
  return DOMAIN_DEFAULT_TAB[domain];
}

export class WorkspaceNavigationStoreManager {
  private state: WorkspaceNavigationState = {
    activeTab: 'dashboard',
    lastTabByDomain: { dashboard: 'dashboard' },
    scrollByView: {},
    workflowSection: 'library',
    workflowSelectedId: null,
    workflowSelectedNodeKey: null,
    workflowSelectedRunId: null,
    workflowDraft: null,
  };

  private listeners = new Set<() => void>();

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): WorkspaceNavigationState => this.state;

  private notify(): void {
    for (const listener of Array.from(this.listeners)) {
      listener();
    }
  }

  setActiveTab(tab: UnifiedTabType): void {
    const domain = resolveDomainFromTab(tab);
    if (
      this.state.activeTab === tab &&
      this.state.lastTabByDomain[domain] === tab
    ) {
      return;
    }
    this.state = {
      ...this.state,
      activeTab: tab,
      lastTabByDomain: {
        ...this.state.lastTabByDomain,
        [domain]: tab,
      },
    };
    this.notify();
  }

  switchDomain(domain: UnifiedDomain): UnifiedTabType {
    const currentDomain = resolveDomainFromTab(this.state.activeTab);
    if (currentDomain === domain) {
      return this.state.activeTab;
    }
    const targetTab = resolveTabForDomain(domain, this.state.lastTabByDomain);
    this.setActiveTab(targetTab);
    return targetTab;
  }

  /**
   * Synchronizes the active tab immediately when WorkspaceViewer mounts or opens
   * from an Orb dock click so a single click never gets stuck on `'dashboard'`.
   */
  syncFromBoardDomain(domain?: UnifiedDomain | null): UnifiedTabType {
    if (!domain) {
      return this.state.activeTab;
    }
    return this.switchDomain(domain);
  }

  setViewScroll(viewKey: string, scrollTop: number): void {
    const safeTop = Math.max(0, Math.round(scrollTop));
    if (this.state.scrollByView[viewKey] === safeTop) {
      return;
    }
    this.state = {
      ...this.state,
      scrollByView: {
        ...this.state.scrollByView,
        [viewKey]: safeTop,
      },
    };
    this.notify();
  }

  setWorkflowStudioState(patch: {
    workflowSection?: WorkflowStudioSection;
    workflowSelectedId?: string | null;
    workflowSelectedNodeKey?: string | null;
    workflowSelectedRunId?: string | null;
    workflowDraft?: WorkflowDraftSnapshot | null;
  }): void {
    this.state = {
      ...this.state,
      ...(patch.workflowSection !== undefined ? { workflowSection: patch.workflowSection } : {}),
      ...(patch.workflowSelectedId !== undefined ? { workflowSelectedId: patch.workflowSelectedId } : {}),
      ...(patch.workflowSelectedNodeKey !== undefined
        ? { workflowSelectedNodeKey: patch.workflowSelectedNodeKey }
        : {}),
      ...(patch.workflowSelectedRunId !== undefined
        ? { workflowSelectedRunId: patch.workflowSelectedRunId }
        : {}),
      ...(patch.workflowDraft !== undefined ? { workflowDraft: patch.workflowDraft } : {}),
    };
    this.notify();
  }

  resetForTest(): void {
    this.state = {
      activeTab: 'dashboard',
      lastTabByDomain: { dashboard: 'dashboard' },
      scrollByView: {},
      workflowSection: 'library',
      workflowSelectedId: null,
      workflowSelectedNodeKey: null,
      workflowSelectedRunId: null,
      workflowDraft: null,
    };
    this.notify();
  }
}

export const workspaceNavStore = new WorkspaceNavigationStoreManager();

export function useWorkspaceNavStore(): WorkspaceNavigationState {
  return useSyncExternalStore(
    workspaceNavStore.subscribe,
    workspaceNavStore.getSnapshot,
    workspaceNavStore.getSnapshot
  );
}
