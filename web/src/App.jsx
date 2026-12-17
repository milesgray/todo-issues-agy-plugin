import React from 'react';
import { FileLinkTooltip } from '@gravitron-ui';
import { AppProvider } from './store/AppContext.jsx';
import TopBarHost from './components/TopBarHost.jsx';
import QuotaBanner from './components/QuotaBanner.jsx';
import Header from './components/Header.jsx';
import Board from './components/Board.jsx';
import IssueDetailModal from './components/IssueDetailModal.jsx';
import Dock from './components/Dock.jsx';
import IssueFormModal from './components/IssueFormModal.jsx';
import ConfigModal from './components/ConfigModal.jsx';
import DiagramModal from './components/DiagramModal.jsx';
import Toast from './components/Toast.jsx';

export default function App() {
  return (
    <AppProvider>
      <TopBarHost />
      <div className="ti-shell">
        <QuotaBanner />
        <Header />
        <Board />
      </div>
      <IssueDetailModal />
      <Dock />
      <IssueFormModal />
      <ConfigModal />
      <DiagramModal />
      <Toast />
      <FileLinkTooltip openFileEndpoint="/api/open-file" />
    </AppProvider>
  );
}
