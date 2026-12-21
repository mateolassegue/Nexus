import React, { useMemo } from 'react';
import { Background, ReactFlow, ReactFlowProvider } from '@xyflow/react';
import { ChainEdgeDTO, ChainNodeDTO } from '../types';
import { ChainNode } from './ChainNode';

interface GraphPreviewProps {
  nodes: ChainNodeDTO[];
  edges: ChainEdgeDTO[];
}

const nodeTypes = { agentNode: ChainNode };

export const GraphPreview: React.FC<GraphPreviewProps> = ({ nodes, edges }) => {
  const rfEdges = useMemo(
    () =>
      edges.map((e) => ({
        ...e,
        animated: true,
        style: { stroke: e.data?.status === 'error' ? '#FFB4AB' : '#6BD8CB', strokeWidth: 2 },
      })),
    [edges],
  );

  return (
    <div className="dark h-44 w-full overflow-hidden rounded-lg border border-outline-variant bg-surface-container-low">
      <ReactFlowProvider>
        <ReactFlow
          nodes={nodes as never}
          edges={rfEdges as never}
          nodeTypes={nodeTypes}
          fitView
          fitViewOptions={{ padding: 0.2 }}
          minZoom={0.15}
          nodesDraggable={false}
          nodesConnectable={false}
          elementsSelectable={false}
          zoomOnScroll={false}
          panOnDrag={false}
          proOptions={{ hideAttribution: true }}
        >
          <Background gap={18} size={1} color="#434655" />
        </ReactFlow>
      </ReactFlowProvider>
    </div>
  );
};
