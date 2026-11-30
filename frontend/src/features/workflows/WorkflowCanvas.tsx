import React, { useCallback, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  GitBranch,
  Loader2,
  Maximize2,
  Pause,
  ShieldAlert,
  Sparkles,
  Trash2,
  XCircle,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import type {
  NodeTypeContract,
  StepStatus,
  ValidationIssue,
  WorkflowDefinition,
  WorkflowEdgeDef,
  WorkflowNodeDef,
  WorkflowStepRunRecord,
} from './types';

export const NODE_WIDTH = 246;
export const NODE_BASE_HEIGHT = 104;

export interface WorkflowCanvasProps {
  definition: WorkflowDefinition;
  contracts: Record<string, NodeTypeContract>;
  selectedNodeKey: string | null;
  selectedEdgeIndex: number | null;
  validationIssues?: ValidationIssue[];
  stepRunsByNode?: Record<string, WorkflowStepRunRecord>;
  readOnly?: boolean;
  onSelectNode: (nodeKey: string | null) => void;
  onSelectEdge: (edgeIdx: number | null) => void;
  onMoveNode: (nodeKey: string, x: number, y: number) => void;
  onConnectPorts: (sourceKey: string, sourcePort: string, targetKey: string, targetPort: string) => void;
  onDeleteEdge: (edgeIdx: number) => void;
  onDropNewNode?: (nodeType: string, x: number, y: number) => void;
  onAutoLayout?: () => void;
}

const CATEGORY_ACCENTS: Record<string, { border: string; pill: string; bar: string; label: string }> = {
  trigger: { border: 'border-sky-400/40', pill: 'bg-sky-500/15 text-sky-300', bar: 'bg-sky-400', label: 'Trigger' },
  ai_agent: { border: 'border-indigo-400/40', pill: 'bg-indigo-500/15 text-indigo-300', bar: 'bg-indigo-400', label: 'AI Agent' },
  mission: { border: 'border-violet-400/40', pill: 'bg-violet-500/15 text-violet-300', bar: 'bg-violet-400', label: 'Mission' },
  logic: { border: 'border-amber-400/40', pill: 'bg-amber-500/15 text-amber-300', bar: 'bg-amber-400', label: 'Lógica' },
  integration: { border: 'border-cyan-400/40', pill: 'bg-cyan-500/15 text-cyan-300', bar: 'bg-cyan-400', label: 'Integração' },
  data: { border: 'border-teal-400/40', pill: 'bg-teal-500/15 text-teal-300', bar: 'bg-teal-400', label: 'Dados' },
  approval: { border: 'border-orange-400/45', pill: 'bg-orange-500/15 text-orange-300', bar: 'bg-orange-400', label: 'Aprovação' },
  output: { border: 'border-emerald-400/40', pill: 'bg-emerald-500/15 text-emerald-300', bar: 'bg-emerald-400', label: 'Saída' },
  custom: { border: 'border-fuchsia-400/40', pill: 'bg-fuchsia-500/15 text-fuchsia-300', bar: 'bg-fuchsia-400', label: 'Personalizado' },
};

function stepStatusBadge(status?: StepStatus) {
  switch (status) {
    case 'running':
      return {
        label: 'A executar',
        cls: 'bg-sky-500/20 text-sky-300 border-sky-400/40',
        ring: 'ring-2 ring-sky-400/60 shadow-[0_0_24px_rgba(56,189,248,0.22)]',
        icon: <Loader2 className="h-3 w-3 animate-spin" />,
      };
    case 'waiting_approval':
      return {
        label: 'Aguarda Aprovação',
        cls: 'bg-amber-500/20 text-amber-200 border-amber-400/45',
        ring: 'ring-2 ring-amber-400/60 shadow-[0_0_24px_rgba(251,191,36,0.2)]',
        icon: <ShieldAlert className="h-3 w-3" />,
      };
    case 'completed':
      return {
        label: 'Concluído',
        cls: 'bg-emerald-500/20 text-emerald-300 border-emerald-400/40',
        ring: 'ring-1 ring-emerald-400/50',
        icon: <CheckCircle2 className="h-3 w-3" />,
      };
    case 'failed':
      return {
        label: 'Erro',
        cls: 'bg-rose-500/20 text-rose-300 border-rose-400/45',
        ring: 'ring-2 ring-rose-500/60',
        icon: <XCircle className="h-3 w-3" />,
      };
    case 'paused':
      return {
        label: 'Em Pausa',
        cls: 'bg-amber-500/15 text-amber-300 border-amber-400/35',
        ring: 'ring-1 ring-amber-400/40',
        icon: <Pause className="h-3 w-3" />,
      };
    case 'skipped':
      return {
        label: 'Ignorado',
        cls: 'bg-slate-800/80 text-slate-400 border-slate-700',
        ring: 'opacity-50',
        icon: <GitBranch className="h-3 w-3" />,
      };
    case 'cancelled':
      return {
        label: 'Cancelado',
        cls: 'bg-slate-800/80 text-slate-400 border-slate-700',
        ring: 'opacity-65',
        icon: <XCircle className="h-3 w-3" />,
      };
    case 'pending':
      return {
        label: 'Pendente',
        cls: 'bg-slate-800/60 text-slate-400 border-slate-700',
        ring: '',
        icon: <Clock className="h-3 w-3" />,
      };
    default:
      return null;
  }
}

function getOutputPorts(node: WorkflowNodeDef, contract?: NodeTypeContract): string[] {
  if (contract?.output_ports?.length) {
    return contract.output_ports.map((p) => p.name);
  }
  if (node.node_type === 'logic.if_else') return ['true', 'false'];
  if (node.node_type === 'approval.gate') return ['approved', 'rejected'];
  if (node.node_type === 'logic.switch') return ['case_1', 'case_2', 'case_3', 'default'];
  return ['out'];
}

function portYOffset(portIndex: number, totalPorts: number, nodeHeight: number): number {
  if (totalPorts <= 1) return nodeHeight / 2;
  const topPad = 36;
  const usable = Math.max(36, nodeHeight - topPad - 18);
  return topPad + (usable * portIndex) / (totalPorts - 1);
}

export const WorkflowCanvas: React.FC<WorkflowCanvasProps> = ({
  definition,
  contracts,
  selectedNodeKey,
  selectedEdgeIndex,
  validationIssues = [],
  stepRunsByNode,
  readOnly = false,
  onSelectNode,
  onSelectEdge,
  onMoveNode,
  onConnectPorts,
  onDeleteEdge,
  onDropNewNode,
  onAutoLayout,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState({ x: 40, y: 40 });
  const [connectingFrom, setConnectingFrom] = useState<{
    nodeKey: string;
    port: string;
    x: number;
    y: number;
  } | null>(null);
  const [mouseWorld, setMouseWorld] = useState<{ x: number; y: number } | null>(null);

  const panDragRef = useRef<{ startX: number; startY: number; origPanX: number; origPanY: number } | null>(null);
  const nodeDragRef = useRef<{
    nodeKey: string;
    startClientX: number;
    startClientY: number;
    origX: number;
    origY: number;
  } | null>(null);

  const issuesByNode = useMemo(() => {
    const map: Record<string, ValidationIssue[]> = {};
    for (const iss of validationIssues) {
      if (iss.node_key) {
        map[iss.node_key] = map[iss.node_key] || [];
        map[iss.node_key].push(iss);
      }
    }
    return map;
  }, [validationIssues]);

  const toWorldCoords = useCallback(
    (clientX: number, clientY: number) => {
      const rect = containerRef.current?.getBoundingClientRect();
      if (!rect) return { x: 0, y: 0 };
      return {
        x: (clientX - rect.left - pan.x) / zoom,
        y: (clientY - rect.top - pan.y) / zoom,
      };
    },
    [pan.x, pan.y, zoom],
  );

  const handleWheel = (e: React.WheelEvent<HTMLDivElement>) => {
    if (e.ctrlKey || e.metaKey || Math.abs(e.deltaY) > 0) {
      const delta = e.deltaY < 0 ? 0.08 : -0.08;
      setZoom((prev) => Math.min(1.8, Math.max(0.42, Number((prev + delta).toFixed(2)))));
    }
  };

  const handleBackgroundPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest('[data-workflow-node]') || (e.target as HTMLElement).closest('[data-workflow-edge]')) {
      return;
    }
    onSelectNode(null);
    onSelectEdge(null);
    setConnectingFrom(null);
    panDragRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      origPanX: pan.x,
      origPanY: pan.y,
    };
  };

  const handlePointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    if (connectingFrom) {
      setMouseWorld(toWorldCoords(e.clientX, e.clientY));
    }
    if (nodeDragRef.current && !readOnly) {
      const drag = nodeDragRef.current;
      const dx = (e.clientX - drag.startClientX) / zoom;
      const dy = (e.clientY - drag.startClientY) / zoom;
      onMoveNode(drag.nodeKey, Math.round(drag.origX + dx), Math.round(drag.origY + dy));
      return;
    }
    if (panDragRef.current) {
      const pd = panDragRef.current;
      setPan({
        x: pd.origPanX + (e.clientX - pd.startX),
        y: pd.origPanY + (e.clientY - pd.startY),
      });
    }
  };

  const handlePointerUp = () => {
    panDragRef.current = null;
    nodeDragRef.current = null;
  };

  const handleDragOver = (e: React.DragEvent<HTMLDivElement>) => {
    if (readOnly) return;
    if (e.dataTransfer.types.includes('application/jarvis-workflow-node')) {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    }
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    if (readOnly || !onDropNewNode) return;
    const nodeType = e.dataTransfer.getData('application/jarvis-workflow-node');
    if (!nodeType) return;
    e.preventDefault();
    const pt = toWorldCoords(e.clientX, e.clientY);
    onDropNewNode(nodeType, Math.round(pt.x - NODE_WIDTH / 2), Math.round(pt.y - 40));
  };

  const nodeMap = useMemo(() => {
    const m: Record<string, WorkflowNodeDef> = {};
    for (const n of definition.nodes) {
      m[n.node_key] = n;
    }
    return m;
  }, [definition.nodes]);

  const computeEdgeGeometry = (edge: WorkflowEdgeDef) => {
    const src = nodeMap[edge.source_node_key];
    const dst = nodeMap[edge.target_node_key];
    if (!src || !dst) return null;

    const srcContract = contracts[src.node_type];
    const srcPorts = getOutputPorts(src, srcContract);
    const portIdx = Math.max(0, srcPorts.indexOf(edge.source_port));
    const srcHeight = NODE_BASE_HEIGHT + Math.max(0, srcPorts.length - 1) * 14;
    const x1 = src.pos_x + NODE_WIDTH;
    const y1 = src.pos_y + portYOffset(portIdx, srcPorts.length, srcHeight);

    const x2 = dst.pos_x;
    const y2 = dst.pos_y + NODE_BASE_HEIGHT / 2;
    const cx = Math.max(55, Math.abs(x2 - x1) * 0.45);
    const d = `M ${x1} ${y1} C ${x1 + cx} ${y1}, ${x2 - cx} ${y2}, ${x2} ${y2}`;
    return { d, x1, y1, x2, y2, midX: (x1 + x2) / 2, midY: (y1 + y2) / 2 };
  };

  return (
    <div
      ref={containerRef}
      data-testid="workflow-canvas"
      onWheel={handleWheel}
      onPointerDown={handleBackgroundPointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onPointerLeave={handlePointerUp}
      onDragOver={handleDragOver}
      onDrop={handleDrop}
      className="relative h-full w-full overflow-hidden bg-[#080c12] select-none cursor-grab active:cursor-grabbing"
      style={{
        backgroundImage: 'radial-gradient(rgba(148, 163, 184, 0.14) 1px, transparent 1px)',
        backgroundSize: `${22 * zoom}px ${22 * zoom}px`,
        backgroundPosition: `${pan.x}px ${pan.y}px`,
      }}
    >
      {/* Top-Right Canvas Controls */}
      <div className="absolute right-4 top-4 z-30 flex items-center gap-1.5 rounded-lg border border-slate-700/90 bg-[#0b111a] p-1 shadow-xl">
        <button
          type="button"
          onClick={() => setZoom((z) => Math.max(0.42, Number((z - 0.12).toFixed(2))))}
          className="flex h-7 w-7 items-center justify-center rounded text-slate-300 hover:bg-slate-800 cursor-pointer"
          title="Diminuir Zoom"
        >
          <ZoomOut className="h-3.5 w-3.5" />
        </button>
        <span className="px-1.5 text-[11px] font-mono text-slate-300">{Math.round(zoom * 100)}%</span>
        <button
          type="button"
          onClick={() => setZoom((z) => Math.min(1.8, Number((z + 0.12).toFixed(2))))}
          className="flex h-7 w-7 items-center justify-center rounded text-slate-300 hover:bg-slate-800 cursor-pointer"
          title="Aumentar Zoom"
        >
          <ZoomIn className="h-3.5 w-3.5" />
        </button>
        <button
          type="button"
          onClick={() => {
            setZoom(1);
            setPan({ x: 40, y: 40 });
          }}
          className="flex h-7 w-7 items-center justify-center rounded text-slate-300 hover:bg-slate-800 cursor-pointer"
          title="Centrar Vista"
        >
          <Maximize2 className="h-3.5 w-3.5" />
        </button>
        {!readOnly && onAutoLayout && (
          <button
            type="button"
            onClick={onAutoLayout}
            className="ml-1 inline-flex h-7 items-center gap-1 rounded border border-sky-400/30 bg-sky-500/10 px-2 text-[11px] font-medium text-sky-300 hover:bg-sky-500/20 cursor-pointer"
            title="Organizar nós automaticamente sem cruzamentos"
          >
            <Sparkles className="h-3 w-3" />
            <span>Auto-Layout</span>
          </button>
        )}
      </div>

      {connectingFrom && (
        <div className="absolute left-4 top-4 z-30 flex items-center gap-2 rounded-lg border border-sky-400/40 bg-sky-950/90 px-3 py-1.5 text-xs text-sky-200 shadow-lg">
          <span>
            A ligar porta <strong className="font-mono">{connectingFrom.nodeKey}:{connectingFrom.port}</strong> — clica na entrada do nó destino
          </span>
          <button
            type="button"
            onClick={() => setConnectingFrom(null)}
            className="rounded bg-white/10 px-1.5 py-0.5 text-[10px] hover:bg-white/20 cursor-pointer"
          >
            Cancelar
          </button>
        </div>
      )}

      {/* World Viewport */}
      <div
        className="absolute inset-0 origin-top-left"
        style={{
          transform: `translate(${pan.x}px, ${pan.y}px) scale(${zoom})`,
        }}
      >
        {/* SVG Edges Layer */}
        <svg className="overflow-visible pointer-events-none absolute left-0 top-0 h-full w-full">
          <defs>
            <marker id="wf-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569" />
            </marker>
            <marker id="wf-arrow-active" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8" />
            </marker>
          </defs>

          {definition.edges.map((edge, idx) => {
            const geom = computeEdgeGeometry(edge);
            if (!geom) return null;
            const isSelected = selectedEdgeIndex === idx;
            const srcRun = stepRunsByNode?.[edge.source_node_key];
            const dstRun = stepRunsByNode?.[edge.target_node_key];
            const isLiveActive =
              (srcRun?.status === 'completed' && dstRun?.status !== 'skipped') ||
              dstRun?.status === 'running';
            const isSkipped = dstRun?.status === 'skipped';
            const stroke = isSelected
              ? '#38bdf8'
              : isLiveActive
              ? '#10b981'
              : isSkipped
              ? '#1e293b'
              : edge.source_port === 'true' || edge.source_port === 'approved'
              ? '#34d399'
              : edge.source_port === 'false' || edge.source_port === 'rejected'
              ? '#fb7185'
              : '#475569';

            return (
              <g key={`${edge.source_node_key}-${edge.source_port}-${edge.target_node_key}-${idx}`} data-workflow-edge className="pointer-events-auto cursor-pointer">
                {/* Invisible wider hit path for easier clicking */}
                <path
                  d={geom.d}
                  fill="none"
                  stroke="transparent"
                  strokeWidth={16}
                  onClick={(e) => {
                    e.stopPropagation();
                    onSelectNode(null);
                    onSelectEdge(idx);
                  }}
                />
                <path
                  d={geom.d}
                  fill="none"
                  stroke={stroke}
                  strokeWidth={isSelected || isLiveActive ? 2.6 : 1.9}
                  strokeDasharray={isSkipped ? '5 4' : undefined}
                  markerEnd={isSelected ? 'url(#wf-arrow-active)' : 'url(#wf-arrow)'}
                />
                {(edge.condition_label || edge.source_port !== 'out') && (
                  <g
                    transform={`translate(${geom.midX}, ${geom.midY})`}
                    onClick={(e) => {
                      e.stopPropagation();
                      onSelectNode(null);
                      onSelectEdge(idx);
                    }}
                  >
                    <rect
                      x={-36}
                      y={-10}
                      width={72}
                      height={20}
                      rx={6}
                      fill="#0b111a"
                      stroke={isSelected ? '#38bdf8' : '#334155'}
                      strokeWidth={1}
                    />
                    <text
                      textAnchor="middle"
                      dominantBaseline="middle"
                      fill={isSelected ? '#7dd3fc' : '#cbd5e1'}
                      fontSize={10}
                      fontFamily="monospace"
                    >
                      {(edge.condition_label || edge.source_port).slice(0, 12)}
                    </text>
                  </g>
                )}
              </g>
            );
          })}

          {connectingFrom && mouseWorld && (
            <path
              d={`M ${connectingFrom.x} ${connectingFrom.y} C ${connectingFrom.x + 70} ${connectingFrom.y}, ${mouseWorld.x - 70} ${mouseWorld.y}, ${mouseWorld.x} ${mouseWorld.y}`}
              fill="none"
              stroke="#38bdf8"
              strokeWidth={2}
              strokeDasharray="6 4"
            />
          )}
        </svg>

        {/* Nodes Layer */}
        {definition.nodes.map((node) => {
          const contract = contracts[node.node_type];
          const accent = CATEGORY_ACCENTS[node.category] || CATEGORY_ACCENTS.custom;
          const isSelected = selectedNodeKey === node.node_key;
          const issues = issuesByNode[node.node_key] || [];
          const hasError = issues.some((i) => i.severity === 'error');
          const hasWarning = issues.some((i) => i.severity === 'warning');
          const outPorts = getOutputPorts(node, contract);
          const hasInput = contract ? contract.input_ports.length > 0 : !node.node_type.startsWith('trigger.');
          const stepRun = stepRunsByNode?.[node.node_key];
          const badge = stepStatusBadge(stepRun?.status);
          const nodeHeight = NODE_BASE_HEIGHT + Math.max(0, outPorts.length - 1) * 14;

          return (
            <div
              key={node.node_key}
              data-workflow-node={node.node_key}
              style={{
                left: node.pos_x,
                top: node.pos_y,
                width: NODE_WIDTH,
                minHeight: nodeHeight,
              }}
              onPointerDown={(e) => {
                e.stopPropagation();
                onSelectEdge(null);
                onSelectNode(node.node_key);
                if (!readOnly && !(e.target as HTMLElement).closest('[data-port-handle]')) {
                  nodeDragRef.current = {
                    nodeKey: node.node_key,
                    startClientX: e.clientX,
                    startClientY: e.clientY,
                    origX: node.pos_x,
                    origY: node.pos_y,
                  };
                }
              }}
              className={`absolute rounded-xl border bg-[#0b111a] transition-shadow ${
                isSelected
                  ? 'border-sky-400 shadow-[0_0_24px_rgba(56,189,248,0.2)]'
                  : `${accent.border} hover:border-slate-600`
              } ${badge?.ring || 'shadow-[0_8px_28px_rgba(0,0,0,0.45)]'}`}
            >
              {/* Top Category Color Strip */}
              <div className={`h-1 w-full rounded-t-xl ${accent.bar}`} />

              {/* Input Port Handle */}
              {hasInput && (
                <button
                  type="button"
                  data-port-handle="in"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (!readOnly && connectingFrom && connectingFrom.nodeKey !== node.node_key) {
                      onConnectPorts(connectingFrom.nodeKey, connectingFrom.port, node.node_key, 'in');
                      setConnectingFrom(null);
                    }
                  }}
                  title="Porta de Entrada"
                  className={`absolute -left-2.5 top-1/2 -translate-y-1/2 h-4 w-4 rounded-full border-2 transition cursor-pointer ${
                    connectingFrom && connectingFrom.nodeKey !== node.node_key
                      ? 'border-sky-300 bg-sky-500 scale-125 animate-pulse'
                      : 'border-slate-600 bg-[#0f1722] hover:border-sky-400'
                  }`}
                />
              )}

              {/* Card Body */}
              <div className="px-3.5 py-2.5 pr-7">
                <div className="flex items-center justify-between gap-2">
                  <span className={`inline-flex items-center rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${accent.pill}`}>
                    {accent.label}
                  </span>
                  <div className="flex items-center gap-1">
                    {hasError && (
                      <span title={issues.find((i) => i.severity === 'error')?.message} className="text-rose-400">
                        <AlertTriangle className="h-3.5 w-3.5" />
                      </span>
                    )}
                    {!hasError && hasWarning && (
                      <span title={issues.find((i) => i.severity === 'warning')?.message} className="text-amber-400">
                        <AlertTriangle className="h-3.5 w-3.5" />
                      </span>
                    )}
                    {!hasError && !hasWarning && !badge && (
                      <span title="Configuração válida" className="text-emerald-400/80">
                        <CheckCircle2 className="h-3.5 w-3.5" />
                      </span>
                    )}
                  </div>
                </div>

                <h4 className="mt-1.5 truncate text-xs font-semibold text-slate-100" title={node.label}>
                  {node.label}
                </h4>
                <p className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-slate-400">
                  {node.description || contract?.description || node.node_type}
                </p>

                {badge && (
                  <div className={`mt-2 inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-[10px] font-medium ${badge.cls}`}>
                    {badge.icon}
                    <span>{badge.label}</span>
                    {stepRun?.duration_ms != null && (
                      <span className="ml-1 opacity-75 font-mono">{stepRun.duration_ms}ms</span>
                    )}
                  </div>
                )}
              </div>

              {/* Output Port Handle(s) */}
              {outPorts.map((portName, pIdx) => {
                const yOff = portYOffset(pIdx, outPorts.length, nodeHeight);
                const isActiveOrigin =
                  connectingFrom?.nodeKey === node.node_key && connectingFrom?.port === portName;
                const dotColor =
                  portName === 'true' || portName === 'approved'
                    ? 'border-emerald-400 bg-emerald-950'
                    : portName === 'false' || portName === 'rejected'
                    ? 'border-rose-400 bg-rose-950'
                    : 'border-sky-400/70 bg-[#0f1722]';
                return (
                  <div
                    key={portName}
                    style={{ top: yOff - 8 }}
                    className="absolute -right-2.5 flex items-center gap-1"
                  >
                    {outPorts.length > 1 && (
                      <span className="pointer-events-none mr-1 rounded bg-[#080c12]/90 px-1 text-[9px] font-mono text-slate-300">
                        {portName}
                      </span>
                    )}
                    <button
                      type="button"
                      data-port-handle={portName}
                      onClick={(e) => {
                        e.stopPropagation();
                        if (readOnly) return;
                        setConnectingFrom({
                          nodeKey: node.node_key,
                          port: portName,
                          x: node.pos_x + NODE_WIDTH,
                          y: node.pos_y + yOff,
                        });
                      }}
                      title={`Ligar saída: ${portName}`}
                      className={`h-4 w-4 rounded-full border-2 transition cursor-pointer ${dotColor} ${
                        isActiveOrigin ? 'scale-125 ring-2 ring-sky-400' : 'hover:scale-110'
                      }`}
                    />
                  </div>
                );
              })}
            </div>
          );
        })}
      </div>

      {/* Selected Edge Quick Delete Pill */}
      {!readOnly && selectedEdgeIndex !== null && definition.edges[selectedEdgeIndex] && (
        <div className="absolute bottom-4 left-1/2 z-30 -translate-x-1/2 flex items-center gap-3 rounded-lg border border-sky-400/35 bg-[#0b111a]/95 px-3.5 py-2 text-xs text-slate-200 shadow-2xl">
          <span className="font-mono text-[11px]">
            {definition.edges[selectedEdgeIndex].source_node_key}:
            {definition.edges[selectedEdgeIndex].source_port} →{' '}
            {definition.edges[selectedEdgeIndex].target_node_key}
          </span>
          <button
            type="button"
            onClick={() => onDeleteEdge(selectedEdgeIndex)}
            className="inline-flex items-center gap-1 rounded bg-rose-500/20 border border-rose-400/40 px-2 py-1 text-[11px] font-medium text-rose-200 hover:bg-rose-500/30 cursor-pointer"
          >
            <Trash2 className="h-3 w-3" />
            <span>Remover Ligação</span>
          </button>
        </div>
      )}
    </div>
  );
};
