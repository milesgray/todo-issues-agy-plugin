import React from 'react';
import { useApp } from '../../store/AppContext.jsx';

export default function HeaderProjectBar() {
  const { state, actions } = useApp();
  const projects = Array.from(
    new Set([state.activeProject, ...state.knownProjects].filter((p) => typeof p === 'string' && p.trim().length > 0))
  );
  return (
    <div className="ti-field-inline">
      <label className="ti-meta-label" htmlFor="projectSelect">ACTIVE PROJECT</label>
      <div className="ti-project-bar">
        <select
          id="projectSelect"
          className="ti-select"
          title="Active project scope"
          value={state.activeProject || ''}
          onChange={(e) => actions.setProject(e.target.value)}
        >
          {projects.map((p) => {
            const shortName = p.split('/').filter(Boolean).slice(-2).join('/');
            return (
              <option key={p} value={p}>{`${shortName || p} (${p})`}</option>
            );
          })}
        </select>
        <label className="ti-pill-toggle" title="Show issues from all repositories">
          <input
            type="checkbox"
            id="chkAllProjects"
            checked={state.allProjects}
            onChange={(e) => actions.setAllProjects(e.target.checked)}
          />
          <span>All Projects</span>
        </label>
      </div>
    </div>
  );
}
