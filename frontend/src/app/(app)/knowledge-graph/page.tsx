"use client";
import React, { useState, useEffect, useCallback } from 'react';
import { motion } from 'framer-motion';
import { Network, Loader2, Layers } from 'lucide-react';
import { usePlatformStore, displayDatasetName } from '@/store/platformStore';
import { backendFetch } from '@/lib/backendClient';
import { useAiPersona } from '@/hooks/useAiPersona';
import Link from 'next/link';
import {
  ReactFlow,
  Background,
  Controls,
  MiniMap,
  Node,
  Edge,
  MarkerType
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Button } from '@/components/ui/Button';
import { EmptyState } from '@/components/ui/EmptyState';

export default function KnowledgeGraphPage() {
  const { isExecutive } = useAiPersona();
  const datasetName = usePlatformStore(state => state.datasetName);
  const fetchHistory = usePlatformStore(state => state.fetchHistory);
  const fetchAutoML = usePlatformStore(state => state.fetchAutoML);
  const fetchProfile = usePlatformStore(state => state.fetchProfile);
  const [nodes, setNodes] = useState<Node[]>([]);
  const [edges, setEdges] = useState<Edge[]>([]);
  const [isLoading, setIsLoading] = useState(true);

  const buildGraph = useCallback(async () => {
    setIsLoading(true);
    const historyData = await fetchHistory();
    
    // If we have a dataset, also fetch profile and automl data
    if (datasetName) {
      await fetchProfile();
      try { await fetchAutoML(); } catch { /* ok if no model trained yet */ }
    }

    const state = usePlatformStore.getState();
    const currentProfile = state.profileData;
    const currentAutoML = state.automlData;

    const graphNodes: Node[] = [];
    const graphEdges: Edge[] = [];

    // Central dataset node
    if (datasetName) {
      graphNodes.push({
        id: 'dataset',
        position: { x: 400, y: 50 },
        data: { label: `${displayDatasetName(datasetName)}\nOpen dataset` },
        style: { 
          background: 'var(--surface-primary)', 
          color: 'var(--text-primary)', 
          padding: '16px 24px', 
          borderRadius: '6px', 
          fontSize: '12px', 
          fontWeight: 700,
          border: '1.5px solid var(--accent-primary)',
          whiteSpace: 'pre-line' as any
        }
      });
    }

    // Profile stats node
    if (currentProfile) {
      graphNodes.push({
        id: 'profile',
        position: { x: 100, y: 220 },
        data: { label: `Profile Telemetry\n${currentProfile.rows ? Number(currentProfile.rows).toLocaleString() : 0} rows × ${currentProfile.cols || 0} cols` },
        style: { 
          background: 'var(--surface-primary)', 
          border: '1px solid var(--border-strong)', 
          color: 'var(--text-primary)',
          padding: '12px 18px', 
          borderRadius: '6px', 
          fontSize: '12px', 
          fontWeight: 600, 
          whiteSpace: 'pre-line' as any 
        }
      });
      graphEdges.push({ 
        id: 'e-ds-profile', 
        source: 'dataset', 
        target: 'profile', 
        animated: true, 
        style: { stroke: 'var(--border-strong)', strokeWidth: 1.5 }, 
        markerEnd: { type: MarkerType.ArrowClosed, color: 'var(--border-strong)' } 
      });
    }

    // AutoML nodes
    if (currentAutoML) {
      graphNodes.push({
        id: 'automl',
        position: { x: 700, y: 220 },
        data: { label: `AutoML Engine\n${currentAutoML.problem_type || 'Tabular'}: ${currentAutoML.best_model || 'Pipeline Ready'}` },
        style: { 
          background: 'var(--surface-primary)', 
          border: '1px solid var(--border-strong)', 
          color: 'var(--text-primary)',
          padding: '12px 18px', 
          borderRadius: '6px', 
          fontSize: '12px', 
          fontWeight: 600, 
          whiteSpace: 'pre-line' as any 
        }
      });
      graphEdges.push({ 
        id: 'e-ds-automl', 
        source: 'dataset', 
        target: 'automl', 
        animated: true, 
        style: { stroke: 'var(--border-strong)', strokeWidth: 1.5 }, 
        markerEnd: { type: MarkerType.ArrowClosed, color: 'var(--border-strong)' } 
      });

      // Leaderboard models
      (currentAutoML.leaderboard || []).slice(0, 4).forEach((model: any, i: number) => {
        const nodeId = `model-${i}`;
        const scoreVal = typeof model.score === 'number' ? model.score : (typeof model.accuracy === 'number' ? model.accuracy : null);
        graphNodes.push({
          id: nodeId,
          position: { x: 550 + i * 180, y: 390 },
          data: { label: `${model.model || `Model ${i+1}`}\nScore: ${scoreVal !== null ? scoreVal.toFixed(3) : 'N/A'}` },
          style: { 
            background: 'var(--surface-primary)', 
            border: `1px solid ${i === 0 ? 'var(--accent-primary)' : 'var(--border-strong)'}`, 
            color: 'var(--text-primary)',
            padding: '10px 14px', 
            borderRadius: '6px', 
            fontSize: '12px', 
            fontWeight: 600, 
            whiteSpace: 'pre-line' as any
          }
        });
        graphEdges.push({ 
          id: `e-automl-${nodeId}`, 
          source: 'automl', 
          target: nodeId, 
          style: { stroke: 'var(--border-strong)', strokeWidth: 1.5 }, 
          markerEnd: { type: MarkerType.ArrowClosed, color: 'var(--border-strong)' } 
        });
      });
    }

    // Real backend Document / Pipeline / Conversation entities
    try {
      const kgRes = await backendFetch('/api/v1/platform/knowledge-graph');
      if (kgRes.ok) {
        const kgJson = await kgRes.json();
        const docNodes = (kgJson?.data?.nodes || []).filter((n: any) => n.kind === 'document' || n.kind === 'conversation');
        docNodes.slice(0, 5).forEach((dn: any, idx: number) => {
          graphNodes.push({
            id: dn.id,
            position: { x: 60 + idx * 175, y: 540 },
            data: { label: dn.label },
            style: {
              background: 'var(--surface-primary)',
              border: '1px solid var(--border-strong)',
              color: 'var(--text-primary)',
              padding: '10px 14px',
              borderRadius: '6px',
              fontSize: '12px',
              whiteSpace: 'pre-line' as any,
            },
          });
          if (datasetName && graphNodes.some((x) => x.id === 'dataset')) {
            graphEdges.push({
              id: `e-kg-${dn.id}`,
              source: 'dataset',
              target: dn.id,
              style: { stroke: 'var(--border-strong)', strokeDasharray: '4 4' },
            });
          }
        });
      }
    } catch {
      // ignore optional KG edge hydration error
    }

    // Experiment run nodes from history
    const runs = historyData?.runs || [];
    runs.slice(0, 5).forEach((run: any, i: number) => {
      const nodeId = `run-${i}`;
      graphNodes.push({
        id: nodeId,
        position: { x: 60 + i * 150, y: 420 },
        data: { label: `${displayDatasetName(run.dataset_name || run.dataset || run.name) || `Run ${i + 1}`}\n${run.best_model || run.model || run.status || 'Recorded'}` },
        style: { 
          background: 'var(--surface-primary)', 
          border: '1px solid var(--border-strong)', 
          color: 'var(--text-primary)',
          padding: '10px 14px', 
          borderRadius: '6px', 
          fontSize: '12px', 
          fontWeight: 500, 
          whiteSpace: 'pre-line' as any 
        }
      });
      if (datasetName) {
        graphEdges.push({ 
          id: `e-ds-${nodeId}`, 
          source: 'dataset', 
          target: nodeId, 
          style: { stroke: 'var(--border-strong)', strokeDasharray: '4 4' } 
        });
      }
    });

    // Decision Intelligence node
    if (datasetName || runs.length > 0) {
      graphNodes.push({
        id: 'decision-intel',
        position: { x: 380, y: 550 },
        data: { label: isExecutive ? 'Recommendations' : 'Decision notes' },
        style: {
          background: 'var(--surface-primary)',
          color: 'var(--text-primary)',
          padding: '14px 22px', 
          borderRadius: '6px', 
          fontSize: '12px', 
          fontWeight: 700,
          border: '1px solid var(--border-strong)', 
          whiteSpace: 'pre-line' as any
        }
      });
      if (datasetName) {
        graphEdges.push({ 
          id: 'e-ds-di', 
          source: 'dataset', 
          target: 'decision-intel', 
          animated: true, 
          style: { stroke: 'var(--border-strong)', strokeWidth: 1.5 }, 
          markerEnd: { type: MarkerType.ArrowClosed, color: 'var(--border-strong)' } 
        });
      }
    }

    setNodes(graphNodes);
    setEdges(graphEdges);
    setIsLoading(false);
  }, [datasetName, fetchHistory, fetchProfile, fetchAutoML, isExecutive]);

  useEffect(() => {
    buildGraph();
  }, [buildGraph]);

  return (
    <div className="w-full flex flex-col gap-8 pb-12 max-w-6xl mx-auto pt-6 px-4 md:px-0">
      
      {/* Header */}
      <div className="flex flex-col md:flex-row md:items-end justify-between gap-4 border-b border-slate-800/80 pb-6">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
            Knowledge graph
          </h1>
          <p className="text-[var(--text-secondary)] text-sm mt-1">
            Topological map of datasets, neural architecture nodes, benchmarks, and meta-learning models.
          </p>
        </div>
        <Link href="/data-dock">
          <Button variant="outline" size="sm">
            <Layers className="w-4 h-4 mr-2" />
            Switch Active Dataset
          </Button>
        </Link>
      </div>

      {isLoading ? (
        <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-primary)] p-16 flex flex-col items-center justify-center min-h-[500px] gap-4">
          <div className="w-12 h-12 rounded-xl bg-[var(--accent-soft-alpha)] border border-[var(--accent-primary)]/30 flex items-center justify-center">
            <Loader2 size={24} className="text-[var(--accent-primary)] animate-spin" />
          </div>
          <p className="text-[var(--text-secondary)] font-medium">Constructing neural topology & relationship vectors...</p>
        </div>
      ) : nodes.length === 0 ? (
        <div className="w-full flex items-center justify-center min-h-[55vh]">
          <EmptyState
            icon={Network}
            title="Knowledge Graph Empty"
            description="Ingest datasets and trigger model training to populate real-time topological lineage and meta-learning nodes."
            actionLabel="Ingest Dataset"
            actionHref="/data-dock"
          />
        </div>
      ) : (
        <motion.div
          initial={{ opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-primary)] overflow-hidden"
          style={{ height: 680 }}
        >
          <ReactFlow
            nodes={nodes}
            edges={edges}
            fitView
            attributionPosition="bottom-left"
            style={{ width: '100%', height: '100%', backgroundColor: 'var(--background)' }}
          >
            <Background color="var(--border-subtle)" gap={20} size={1} />
            <Controls className="bg-[var(--surface-primary)] border border-[var(--border-subtle)] text-[var(--text-primary)] fill-[var(--text-primary)]" />
            <MiniMap 
              style={{ background: 'var(--surface-secondary)', border: '1px solid var(--border-subtle)', borderRadius: '8px' }}
              nodeColor={(node) => {
                if (node.id === 'dataset') return 'var(--accent-primary)';
                if (node.id === 'decision-intel') return 'var(--chart-neutral)';
                if (node.id === 'automl') return 'var(--chart-neutral)';
                if (node.id === 'profile') return 'var(--chart-neutral)';
                return 'var(--chart-neutral)';
              }}
            />
          </ReactFlow>
        </motion.div>
      )}

      {/* Legend */}
      <div className="flex flex-wrap items-center gap-6 p-4 rounded-xl bg-[var(--surface-secondary)]/50 border border-[var(--border-subtle)] text-xs text-[var(--text-secondary)] font-mono">
        <div className="flex items-center gap-2"><div className="w-3 h-3 rounded-full bg-[var(--accent-primary)]" /> Active Dataset</div>
        <div className="flex items-center gap-2"><div className="w-3 h-3 rounded-full bg-[var(--success)]" /> Profiling Node</div>
        <div className="flex items-center gap-2"><div className="w-3 h-3 rounded-full bg-[var(--accent-primary)]" /> AutoML Engine</div>
        <div className="flex items-center gap-2"><div className="w-3 h-3 rounded-full bg-[var(--accent-primary)]" /> Neural Candidates</div>
        <div className="flex items-center gap-2"><div className="w-3 h-3 rounded-full bg-[var(--accent-primary)]" /> Meta-Learning Core</div>
        <div className="flex items-center gap-2"><div className="w-3 h-3 rounded-full bg-[var(--info)]" /> Historical Runs</div>
      </div>
    </div>
  );
}
