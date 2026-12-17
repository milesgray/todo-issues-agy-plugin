import React from 'react';
import { formatTokenCount, formatTokenTooltip, isIssueLive } from '../../lib/format.js';

/** Token usage badge with live pulse dot. Re-renders when issue.token_usage changes. */
export function TokenBadge({ issue }) {
  const usage = (issue && issue.token_usage) || {};
  const total = Number(usage.total_tokens) || 0;
  const live = isIssueLive(issue, usage);
  const classes = ['ti-token-badge', 'mono'];
  if (live) classes.push('live');
  if (total <= 0) classes.push('zero');
  return (
    <span className={classes.join(' ')} data-issue-tokens={issue?.id} title={formatTokenTooltip(usage)}>
      {live && <span className="ti-token-pulse-dot" aria-hidden="true"></span>}
      <span>{formatTokenCount(total)}</span>
    </span>
  );
}

export default TokenBadge;
