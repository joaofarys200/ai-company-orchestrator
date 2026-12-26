/**
 * Pure navigation, domain-context, and canonical agent routing helpers shared
 * across App, WorkspaceViewer, ChatPanel, HologramCore, and Node contract tests.
 */

export type UnifiedDomain =
  | 'dashboard'
  | 'study'
  | 'project'
  | 'swarm'
  | 'proactive'
  | 'mcp'
  | 'computer'
  | 'obsidian'
  | 'workflow'
  | 'missions'
  | 'sentinel';

export type UnifiedTabType =
  | 'dashboard'
  | 'files'
  | 'coding'
  | 'architecture'
  | 'preview'
  | 'terminal'
  | 'kanban'
  | 'debates'
  | 'knowledge'
  | 'rules'
  | 'mission_control'
  | 'planner'
  | 'study'
  | 'lectures'
  | 'swarms'
  | 'proactive'
  | 'mcp'
  | 'computer'
  | 'sentinel'
  | 'workflows';

export interface RailDomainSpec {
  id: UnifiedDomain;
  label: string;
  shortLabel: string;
  title: string;
  defaultTab: UnifiedTabType;
}

export const RAIL_DOMAINS: readonly RailDomainSpec[] = [
  {
    id: 'study',
    label: 'Estudos',
    shortLabel: 'Estudos',
    title: 'Estudos, Leitura PDF & Vídeo, Síntese e Prática',
    defaultTab: 'study',
  },
  {
    id: 'project',
    label: 'Código',
    shortLabel: 'Código',
    title: 'Código, Editor Monaco, Arquitetura & Live Preview',
    defaultTab: 'files',
  },
  {
    id: 'swarm',
    label: 'Swarms',
    shortLabel: 'Swarms',
    title: 'Agent Swarms — Orquestração Paralela de Subagentes em Contextos Isolados',
    defaultTab: 'swarms',
  },
  {
    id: 'proactive',
    label: 'Proativos',
    shortLabel: 'Proativos',
    title: 'Agentes Proativos em Segundo Plano, System Tray & Briefings (Alt+Space)',
    defaultTab: 'proactive',
  },
  {
    id: 'mcp',
    label: 'Conectores',
    shortLabel: 'MCP',
    title: 'Ecossistema MCP (Canva, GitHub, Notion, Figma, Google Workspace) & UI Generativa',
    defaultTab: 'mcp',
  },
  {
    id: 'computer',
    label: 'Ecrã',
    shortLabel: 'Ecrã',
    title: 'Ecrã & Ações — Computer Agent Win32 / UIA ao vivo',
    defaultTab: 'computer',
  },
  {
    id: 'obsidian',
    label: 'Obsidian',
    shortLabel: 'Obsidian',
    title: 'Obsidian Knowledge Vault & Grafo 10D',
    defaultTab: 'knowledge',
  },
  {
    id: 'workflow',
    label: 'Workflows',
    shortLabel: 'Workflows',
    title: 'Workflow Studio, Nós & Execuções',
    defaultTab: 'workflows',
  },
  {
    id: 'sentinel',
    label: 'Sentinel',
    shortLabel: 'Sentinel',
    title: 'Sentinel Watchdog, Auditoria & Permissões',
    defaultTab: 'sentinel',
  },
] as const;

export type CanonicalAgentId = 'alex' | 'clara' | 'devon' | 'quinn';

export interface CanonicalAgentSpec {
  id: CanonicalAgentId;
  name: string;
  tag: '[ALEX]' | '[CLARA]' | '[DEVON]' | '[QUINN]';
  role: string;
  specialty: string;
  description: string;
  defaultTask: string;
  command?: '/review' | '/refactor';
  badgeClasses: string;
}

export const CANONICAL_AGENTS: readonly CanonicalAgentSpec[] = [
  {
    id: 'alex',
    name: 'Alex',
    tag: '[ALEX]',
    role: 'Pesquisa, Estudo & Produto',
    specialty: 'Objetivos, Pesquisa & Estudo',
    description:
      'Define objetivos, pesquisa documentação e articula planos de estudo, investigação e requisitos verificáveis.',
    defaultTask:
      'Analisa o contexto atual, sintetiza os requisitos principais e propõe os próximos passos prioritários.',
    badgeClasses: 'border-sky-400/35 bg-sky-500/12 text-sky-200',
  },
  {
    id: 'clara',
    name: 'Clara',
    tag: '[CLARA]',
    role: 'Arquitetura & Design UX',
    specialty: 'Arquitetura, UX & Fluxos',
    description:
      'Estrutura fluxos de utilização, arquitetura modular de componentes e coerência visual e estrutural.',
    defaultTask:
      'Revê a arquitetura e os fluxos atuais, identificando simplificações estruturais de alto impacto.',
    badgeClasses: 'border-indigo-400/35 bg-indigo-500/12 text-indigo-200',
  },
  {
    id: 'devon',
    name: 'Devon',
    tag: '[DEVON]',
    role: 'Engenharia & Implementação',
    specialty: 'Engenharia, Código & Refatoração',
    description:
      'Inspeciona ficheiros, implementa alterações cirúrgicas, executa refatorações e corrige falhas de código.',
    defaultTask:
      'Inspeciona o módulo ativo e implementa uma melhoria ou correção limpa e testável.',
    command: '/refactor',
    badgeClasses: 'border-amber-400/35 bg-amber-500/12 text-amber-200',
  },
  {
    id: 'quinn',
    name: 'Quinn',
    tag: '[QUINN]',
    role: 'QA, Segurança & Validação',
    specialty: 'Qualidade, Testes & Segurança',
    description:
      'Audita alterações, valida contratos, procura riscos de segurança e verifica critérios de aceitação.',
    defaultTask:
      'Executa uma revisão crítica de qualidade, segurança e edge-cases sobre o trabalho atual.',
    command: '/review',
    badgeClasses: 'border-emerald-400/35 bg-emerald-500/12 text-emerald-200',
  },
] as const;

export function getCanonicalAgent(agentId: CanonicalAgentId): CanonicalAgentSpec {
  return CANONICAL_AGENTS.find((a) => a.id === agentId) ?? CANONICAL_AGENTS[0];
}

/**
 * Resolves the initial workspace tab from a domain without flashing `'files'`
 * on Workflow, Missions, or Dashboard entry.
 */
export function resolveInitialWorkspaceTab(domain?: UnifiedDomain | null): UnifiedTabType {
  switch (domain) {
    case 'dashboard':
      return 'dashboard';
    case 'study':
      return 'study';
    case 'swarm':
      return 'swarms';
    case 'proactive':
      return 'proactive';
    case 'mcp':
      return 'mcp';
    case 'computer':
      return 'computer';
    case 'obsidian':
      return 'knowledge';
    case 'sentinel':
      return 'sentinel';
    case 'workflow':
      return 'workflows';
    case 'missions':
      return 'mission_control';
    case 'project':
    default:
      return 'files';
  }
}

/**
 * Maps any workspace tab back to its owning top-level sidebar domain.
 */
export function resolveDomainFromTab(tab: UnifiedTabType): UnifiedDomain {
  switch (tab) {
    case 'dashboard':
      return 'dashboard';
    case 'study':
    case 'lectures':
      return 'study';
    case 'swarms':
      return 'swarm';
    case 'proactive':
      return 'proactive';
    case 'mcp':
      return 'mcp';
    case 'computer':
      return 'computer';
    case 'knowledge':
    case 'rules':
      return 'obsidian';
    case 'sentinel':
      return 'sentinel';
    case 'workflows':
      return 'workflow';
    case 'mission_control':
    case 'planner':
    case 'debates':
      return 'missions';
    case 'files':
    case 'coding':
    case 'architecture':
    case 'preview':
    case 'terminal':
    case 'kanban':
    default:
      return 'project';
  }
}

export function getDomainLabel(domain: UnifiedDomain): string {
  if (domain === 'dashboard') return 'Orbe';
  if (domain === 'missions') return 'Missões';
  return RAIL_DOMAINS.find((item) => item.id === domain)?.label ?? 'Estudos';
}

export interface DomainContextSnapshot {
  domain: UnifiedDomain;
  studyDocTitle?: string | null;
  studyPageNumber?: number | null;
  activeProjectName?: string | null;
  activeFile?: string | null;
  activeNote?: string | null;
  activeWorkflowName?: string | null;
  activeMissionTitle?: string | null;
  sentinelPosture?: string | null;
}

export interface DomainContextSummary {
  domainLabel: string;
  activeEntityLabel: string;
  contextHint: string;
  quickPrompts: Array<{ label: string; prompt: string; preferredAgent?: CanonicalAgentId }>;
}

/**
 * Derives concise contextual UI metadata and curated quick prompts for the unified
 * right-hand JARVIS Assistant panel based on the active domain and entity.
 */
export function buildDomainContextSummary(snapshot: DomainContextSnapshot): DomainContextSummary {
  switch (snapshot.domain) {
    case 'dashboard':
      return {
        domainLabel: 'Início',
        activeEntityLabel: 'Visão Geral do Workspace',
        contextHint: 'Coordenação geral entre Estudos, Código, Vault, Workflows, Missões e Sentinel.',
        quickPrompts: [
          {
            label: 'Resumo do dia',
            prompt: 'Faz um ponto de situação dos projetos, estudos, missões e alertas pendentes.',
            preferredAgent: 'alex',
          },
          {
            label: 'Rever segurança',
            prompt: 'Verifica se existe algum alerta ou permissão pendente no Sentinel.',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'study':
      return {
        domainLabel: 'Estudos',
        activeEntityLabel: snapshot.studyDocTitle?.trim() || 'Nenhum documento selecionado',
        contextHint:
          snapshot.studyDocTitle && snapshot.studyPageNumber
            ? `Página ${snapshot.studyPageNumber} aberta no leitor`
            : 'Leitura, síntese fundamentada e prática ativa',
        quickPrompts: [
          {
            label: 'Explicar secção',
            prompt: snapshot.studyDocTitle
              ? `Explica de forma clara os conceitos centrais da página atual de "${snapshot.studyDocTitle}".`
              : 'Ajuda-me a estruturar o estudo dos documentos na biblioteca.',
            preferredAgent: 'alex',
          },
          {
            label: 'Gerar questões',
            prompt: snapshot.studyDocTitle
              ? `Cria 3 perguntas de teste rápido sobre "${snapshot.studyDocTitle}" com verificação das respostas.`
              : 'Sugere um plano de revisão ativa para hoje.',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'project':
      return {
        domainLabel: 'Código',
        activeEntityLabel: snapshot.activeFile || snapshot.activeProjectName || 'Sem projeto ativo',
        contextHint: snapshot.activeProjectName
          ? `Projeto ${snapshot.activeProjectName}${snapshot.activeFile ? ` • ${snapshot.activeFile}` : ''}`
          : 'Editor de código e arquitetura',
        quickPrompts: [
          {
            label: 'Pedir revisão (Quinn)',
            prompt: snapshot.activeFile
              ? `Quinn, revê "${snapshot.activeFile}" à procura de bugs, edge-cases e melhorias de segurança.`
              : 'Quinn, revê a qualidade e os testes do projeto atual.',
            preferredAgent: 'quinn',
          },
          {
            label: 'Refatorar (Devon)',
            prompt: snapshot.activeFile
              ? `Devon, propõe uma melhoria estrutural limpa em "${snapshot.activeFile}" preservando o comportamento.`
              : 'Devon, analisa a estrutura do projeto e sugere melhorias de implementação.',
            preferredAgent: 'devon',
          },
        ],
      };
    case 'swarm':
      return {
        domainLabel: 'Agent Swarms',
        activeEntityLabel: 'Orquestração Paralela de Subagentes',
        contextHint: 'Ondas paralelas isoladas (Pesquisa, Código, Browser QA e Síntese Final)',
        quickPrompts: [
          {
            label: 'Decompor objetivo (Alex)',
            prompt: 'Alex, ajuda-me a decompor um pedido complexo em subagentes paralelos com critérios claros.',
            preferredAgent: 'alex',
          },
          {
            label: 'Validar isolamento (Quinn)',
            prompt: 'Quinn, analisa os riscos e aprovações necessárias para o próximo Agent Swarm.',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'proactive':
      return {
        domainLabel: 'Agentes Proativos',
        activeEntityLabel: 'Daemon System Tray & Briefings (Alt+Space)',
        contextHint: 'Briefings diários, síntese de aulas, monitor de projetos e patrulha Sentinel em segundo plano',
        quickPrompts: [
          {
            label: 'Resumir briefings',
            prompt: 'Faz um resumo executivo dos briefings mais recentes produzidos pelos agentes proativos.',
            preferredAgent: 'alex',
          },
          {
            label: 'Auditar alertas (Quinn)',
            prompt: 'Quinn, revê eventuais avisos de memória ou alterações detetadas em segundo plano.',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'mcp':
      return {
        domainLabel: 'Conectores MCP',
        activeEntityLabel: 'Canva, GitHub, Notion, Figma & UI Generativa',
        contextHint: 'Servidores Model Context Protocol (stdio / Streamable HTTP) com validação SSRF e aprovação HITL',
        quickPrompts: [
          {
            label: 'Criar checklist interativa',
            prompt: 'Cria um plano estruturado com um bloco ```jarvis-widget do tipo checklist interativa para organizar os meus conectores MCP.',
            preferredAgent: 'clara',
          },
          {
            label: 'Auditar permissões MCP (Quinn)',
            prompt: 'Quinn, explica que ferramentas MCP exigem aprovação HITL no PermissionGateway e como validar conectores com segurança.',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'computer':
      return {
        domainLabel: 'Ecrã & Ações',
        activeEntityLabel: 'Computer Agent (Win32 / UIA)',
        contextHint: 'Perceção de janelas/controlos UIA e execução verificada com aprovação HITL',
        quickPrompts: [
          {
            label: 'Observar ecrã',
            prompt: 'Observa a janela ativa e lista os controlos interativos disponíveis.',
            preferredAgent: 'alex',
          },
          {
            label: 'Validar segurança (Quinn)',
            prompt: 'Quinn, verifica se a ação de ecrã proposta cumpre todas as guardrails do PermissionGateway.',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'obsidian':
      return {
        domainLabel: 'Obsidian',
        activeEntityLabel: snapshot.activeNote?.trim() || 'Cofre Obsidian',
        contextHint: snapshot.activeNote
          ? 'Nota Markdown selecionada no Vault'
          : 'Grafo de conhecimento, ligações e auditoria de qualidade',
        quickPrompts: [
          {
            label: 'Ligar conceitos (Clara)',
            prompt: snapshot.activeNote
              ? `Clara, analisa a nota "${snapshot.activeNote}" e sugere ligações estruturais para outras notas do vault.`
              : 'Clara, identifica notas órfãs e oportunidades de ligação no cofre.',
            preferredAgent: 'clara',
          },
          {
            label: 'Melhorar nota',
            prompt: snapshot.activeNote
              ? `Revê e fortalece a clareza técnica e referências da nota "${snapshot.activeNote}".`
              : 'Avalia a saúde e consistência atual do cofre Obsidian.',
            preferredAgent: 'alex',
          },
        ],
      };
    case 'workflow':
      return {
        domainLabel: 'Workflows',
        activeEntityLabel: snapshot.activeWorkflowName?.trim() || 'Workflow Studio',
        contextHint: 'Construção visual de nós, ligações e monitorização de execuções',
        quickPrompts: [
          {
            label: 'Validar fluxo (Clara)',
            prompt: snapshot.activeWorkflowName
              ? `Clara, avalia a arquitetura e eventuais gargalos do workflow "${snapshot.activeWorkflowName}".`
              : 'Clara, ajuda-me a desenhar um novo workflow automatizado.',
            preferredAgent: 'clara',
          },
          {
            label: 'Testar fiabilidade (Quinn)',
            prompt: 'Quinn, que falhas ou permissões devo validar antes de ativar este workflow?',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'missions':
      return {
        domainLabel: 'Missões',
        activeEntityLabel: snapshot.activeMissionTitle?.trim() || 'Centro de Missões',
        contextHint: 'Coordenação Alex, Clara, Devon e Quinn, plano DAG e debates',
        quickPrompts: [
          {
            label: 'Planear com Alex',
            prompt: 'Alex, decompõe o objetivo atual num plano verificável com critérios de aceitação.',
            preferredAgent: 'alex',
          },
          {
            label: 'Auditar missão (Quinn)',
            prompt: 'Quinn, verifica bloqueios, dependências e riscos das tarefas da missão ativa.',
            preferredAgent: 'quinn',
          },
        ],
      };
    case 'sentinel':
      return {
        domainLabel: 'Sentinel',
        activeEntityLabel: `Postura ${snapshot.sentinelPosture || 'GOOD'}`,
        contextHint: 'Monitorização de processos, rede, persistência e permissões HITL',
        quickPrompts: [
          {
            label: 'Triagem de risco (Quinn)',
            prompt: 'Quinn, resume os eventos e aprovações prioritárias atuais do Sentinel.',
            preferredAgent: 'quinn',
          },
          {
            label: 'Explicar postura',
            prompt: 'Explica o estado atual do watchdog, extensões e alterações de baseline.',
            preferredAgent: 'alex',
          },
        ],
      };
  }
}

/**
 * Formats a prompt targeted at one of the canonical agents (`Alex`, `Clara`, `Devon`, `Quinn`)
 * without mutating explicit slash commands typed by the user.
 */
export function buildCanonicalAgentDirective(
  agentId: CanonicalAgentId | null,
  rawPrompt: string,
  contextSummary?: DomainContextSummary
): string {
  const trimmed = rawPrompt.trim();
  if (!agentId) {
    return trimmed;
  }
  const agent = getCanonicalAgent(agentId);
  const contextSuffix =
    contextSummary && contextSummary.activeEntityLabel
      ? ` [Contexto: ${contextSummary.domainLabel} — ${contextSummary.activeEntityLabel}]`
      : '';

  if (!trimmed) {
    return `/spawn ${agent.name} | ${agent.specialty} | ${agent.defaultTask}${contextSuffix}`;
  }
  if (trimmed.startsWith('/')) {
    return trimmed;
  }
  const lower = trimmed.toLowerCase();
  if (lower.startsWith(agent.name.toLowerCase()) || lower.includes(agent.tag.toLowerCase())) {
    return trimmed;
  }
  return `${agent.tag} ${trimmed}${contextSuffix}`;
}

export interface HumanizedCodingError {
  summary: string;
  detail: string | null;
}

/**
 * Translates raw internal ModelHarness / runtime refusal strings into clear
 * user-facing messages while keeping the original technical string available on demand.
 */
export function humanizeCodingErrorMessage(rawError?: string | null): HumanizedCodingError {
  const raw = String(rawError || '').trim();
  if (!raw) {
    return {
      summary: 'Não foi possível gerar o plano de alteração neste momento.',
      detail: null,
    };
  }
  const normalized = raw.toLowerCase();
  if (normalized.includes('modelharness') || normalized.includes('stopped')) {
    return {
      summary:
        'O planeamento automático foi interrompido antes de concluir as alterações. Tenta formular um objetivo mais específico ou verificar o estado do modelo local.',
      detail: raw,
    };
  }
  if (normalized.includes('timeout') || normalized.includes('timed out')) {
    return {
      summary:
        'O pedido demorou mais tempo do que o previsto. Tenta novamente ou reduz o âmbito da alteração.',
      detail: raw,
    };
  }
  return {
    summary: raw,
    detail: null,
  };
}
