import React from 'react';
import HeaderProjectBar from './header/HeaderProjectBar.jsx';
import HeaderToggles from './header/HeaderToggles.jsx';
import HeaderToolbar from './header/HeaderToolbar.jsx';
import PipelineStrip from './header/PipelineStrip.jsx';

export default function Header() {
  return (
    <section className="ti-header-card" id="pluginHeader">
      <div className="ti-header-top">
        <div className="ti-scope-controls">
          <HeaderProjectBar />
          <HeaderToggles />
        </div>
        <HeaderToolbar />
      </div>
      <PipelineStrip />
    </section>
  );
}
