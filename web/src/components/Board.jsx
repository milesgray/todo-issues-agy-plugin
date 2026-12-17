import React from 'react';
import { useApp } from '../store/AppContext.jsx';
import KanbanView from './board/KanbanView.jsx';
import ListView from './board/ListView.jsx';

export { TokenBadge } from './board/TokenBadge.jsx';

export default function Board() {
  const { state } = useApp();
  const kanban = state.viewMode === 'kanban';
  return (
    <div className="ti-workspace-grid">
      <main className="ti-board-container" id="issueBoardSection">
        <KanbanView hidden={!kanban} />
        <ListView hidden={kanban} />
      </main>
    </div>
  );
}
