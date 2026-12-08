import { apiFetch, authEventSourceUrl } from '../apiFetch';
import { getToken } from '../auth';
import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import './Results.css';
import DraftBanner from './DraftBanner';

import { API_URL } from '../config.js';

const STATUS_LABELS = {
  queued: 'Queued',
  running: 'Running',
  done: 'Done',
  failed: 'Failed',
  cancelled: 'Cancelled',
};

function Results({ refreshSignal, currentSessionId }) {
  const [tasks, setTasks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [expanded, setExpanded] = useState(new Set()); // set of expanded task ids
  const [typeFilter, setTypeFilter] = useState('all'); // all | inference | cellpose | report | markdown_report
  const [statusFilter, setStatusFilter] = useState('all'); // all | queued | done | failed
  const [cancelling, setCancelling] = useState({}); // task id -> true while cancel request in flight

  const fetchTasks = async () => {
    try {
      const res = await apiFetch(`${API_URL}/api/tasks`);
      const data = await res.json();
      setTasks(data.tasks || []);
    } catch {
      // silently fail - backend may not be up yet
    }
    setLoading(false);
  };

  useEffect(() => {
    fetchTasks();
  }, [currentSessionId]);

  // Re-fetch whenever a task event arrives via SSE (parent passes refreshSignal)
  useEffect(() => {
    if (refreshSignal) fetchTasks();
  }, [refreshSignal]);

  const toggle = (id) => setExpanded(prev => {
    const next = new Set(prev);
    next.has(id) ? next.delete(id) : next.add(id);
    return next;
  });

  const handleCancel = async (e, taskId) => {
    e.stopPropagation();
    setCancelling(prev => ({ ...prev, [taskId]: true }));
    try {
      await apiFetch(`${API_URL}/api/tasks/${taskId}/cancel`, { method: 'POST' });
      await fetchTasks();
    } catch {
      // silently fail — task may have already finished
    }
    setCancelling(prev => ({ ...prev, [taskId]: false }));
  };

  const filteredTasks = tasks.filter(t => {
    const typeMatch = typeFilter === 'all' || t.task_type === typeFilter;
    const statusMatch = statusFilter === 'all'
      || (statusFilter === 'queued' && (t.status === 'queued' || t.status === 'running'))
      || (statusFilter === 'done' && t.status === 'done')
      || (statusFilter === 'failed' && t.status === 'failed');
    return typeMatch && statusMatch;
  });

  const currentTasks = currentSessionId
    ? filteredTasks.filter(t => t.session_id === currentSessionId)
    : filteredTasks;
  const otherTasks = currentSessionId
    ? filteredTasks.filter(t => t.session_id !== currentSessionId)
    : [];

  const formatTime = (iso) => {
    if (!iso) return '—';
    return new Date(iso).toLocaleString();
  };

  const formatDuration = (task) => {
    if (!task.created_at || !task.completed_at) return null;
    const ms = new Date(task.completed_at) - new Date(task.created_at);
    if (ms < 60000) return `${Math.round(ms / 1000)}s`;
    const s = Math.round(ms / 1000);
    return `${Math.floor(s / 60)}m ${s % 60}s`;
  };

  return (
    <div className="results-container">
      <div className="results-header">
        <h2>Background Tasks</h2>
        <button className="results-refresh-btn" onClick={fetchTasks}>Refresh</button>
      </div>

      <div className="results-filters">
        <select
          className="filter-select"
          value={typeFilter}
          onChange={e => setTypeFilter(e.target.value)}
        >
          <option value="all">All types</option>
          <option value="inference">Inference</option>
          <option value="cellpose">Cellpose</option>
          <option value="report">Report</option>
          <option value="markdown_report">File Reports</option>
          <option value="fhir">FHIR</option>
        </select>
        <select
          className="filter-select"
          value={statusFilter}
          onChange={e => setStatusFilter(e.target.value)}
        >
          <option value="all">All statuses</option>
          <option value="queued">Queued</option>
          <option value="done">Done</option>
          <option value="failed">Failed</option>
        </select>
      </div>

      {loading && <p className="results-loading">Loading tasks...</p>}

      {!loading && filteredTasks.length === 0 && (
        <div className="results-empty">
          <p>No tasks yet. Ask the assistant to analyze a scan or generate a report.</p>
        </div>
      )}

      {!loading && filteredTasks.length > 0 && (() => {
        const renderCard = (task) => (
          <div key={task.id} className={`task-card task-${task.status}`}>
            <div className="task-card-header" onClick={() => toggle(task.id)}>
              <div className="task-card-left">
                <span className={`status-badge status-${task.status}`}>
                  {(task.status === 'running' || task.status === 'queued') && (
                    <span className="status-spinner" />
                  )}
                  {STATUS_LABELS[task.status] || task.status}
                </span>
                <span className="task-type-badge">{task.task_type}</span>
                <span className="task-description">{task.description}</span>
                {task.input_data?.modality && (
                  <span className="task-meta-tag">{task.input_data.modality}</span>
                )}
                {task.input_data?.body_part && (
                  <span className="task-meta-tag">{task.input_data.body_part}</span>
                )}
              </div>
              <div className="task-card-right">
                {formatDuration(task) && (
                  <span className="task-duration">{formatDuration(task)}</span>
                )}
                <span className="task-time">{formatTime(task.created_at)}</span>
                {(task.status === 'queued' || task.status === 'running') && (
                  <button
                    className="task-cancel-btn"
                    onClick={(e) => handleCancel(e, task.id)}
                    disabled={cancelling[task.id]}
                    title="Cancel task"
                  >
                    {cancelling[task.id] ? '...' : '✕'}
                  </button>
                )}
                <span className="task-chevron">{expanded.has(task.id) ? '▲' : '▼'}</span>
              </div>
            </div>

            {expanded.has(task.id) && (
              <div className="task-card-body">
                {task.task_type === 'inference' && (
                  <div className="task-inference-summary">
                    <div className="task-inference-summary-row">
                      <span className="task-summary-label">File</span>
                      <span className="task-summary-value">
                        {task.input_data?.image_path
                          ? task.input_data.image_path.split('/').pop()
                          : '—'}
                      </span>
                    </div>
                    <div className="task-inference-summary-row">
                      <span className="task-summary-label">Model</span>
                      <span className="task-summary-value">{task.input_data?.model_name || '—'}</span>
                    </div>
                    {task.input_data?.modality && (
                      <div className="task-inference-summary-row">
                        <span className="task-summary-label">Modality</span>
                        <span className="task-summary-value">{task.input_data.modality}</span>
                      </div>
                    )}
                    {task.input_data?.body_part && (
                      <div className="task-inference-summary-row">
                        <span className="task-summary-label">Body Part</span>
                        <span className="task-summary-value">{task.input_data.body_part}</span>
                      </div>
                    )}
                  </div>
                )}

                {task.task_type === 'cellpose' && (
                  <div className="task-inference-summary">
                    <div className="task-inference-summary-row">
                      <span className="task-summary-label">File</span>
                      <span className="task-summary-value">
                        {task.input_data?.image_path
                          ? task.input_data.image_path.split('/').pop()
                          : '—'}
                      </span>
                    </div>
                    <div className="task-inference-summary-row">
                      <span className="task-summary-label">Model</span>
                      <span className="task-summary-value">{task.input_data?.model_type || '—'}</span>
                    </div>
                  </div>
                )}

                {task.status === 'failed' && task.error && (
                  <div className="task-error">{task.error}</div>
                )}

                {task.status === 'done' && task.result && (
                  <TaskResult task={task} />
                )}

                {(task.status === 'queued' || task.status === 'running') && (
                  <p className="task-pending-msg">
                    {task.status === 'queued' ? 'Waiting to start...' : (task.message || 'Running in background...')}
                  </p>
                )}

                <div className="task-meta">
                  <span>Session: {task.session_id?.slice(0, 8)}...</span>
                  {task.completed_at && (
                    <span>Completed: {formatTime(task.completed_at)}</span>
                  )}
                </div>
              </div>
            )}
          </div>
        );

        if (!currentSessionId) {
          return <div className="task-list">{filteredTasks.map(renderCard)}</div>;
        }

        return (
          <>
            <div className="task-section">
              <div className="task-section-header">Current Session</div>
              {currentTasks.length === 0
                ? <p className="results-empty-section">No tasks in the current session.</p>
                : <div className="task-list">{currentTasks.map(renderCard)}</div>}
            </div>
            {otherTasks.length > 0 && (
              <div className="task-section">
                <div className="task-section-header">Previous Sessions</div>
                <div className="task-list">{otherTasks.map(renderCard)}</div>
              </div>
            )}
          </>
        );
      })()}
    </div>
  );
}


function TaskResult({ task }) {
  const result = task.result;

  if (task.task_type === 'inference') {
    // If the result itself contains an error (e.g. task was marked done but MCP returned error)
    if (result?.error) {
      return (
        <div className="task-result-inference">
          <div className="task-error">{result.error}</div>
        </div>
      );
    }

    const structures = result?.results?.detected_structures || [];
    const hasVolume = structures.some(s => s.volume_cm3 != null);
    return (
      <div className="task-result-inference">
        <div className="result-meta-row">
          <span>Model: <strong>{result.model_used || '—'}</strong></span>
          <span>Device: <strong>{result.device_used || '—'}</strong></span>
          <span>Input: <strong>{result.input_image?.split('/').pop() || '—'}</strong></span>
          {result.resolution && (
            <span>Resolution: <strong>{result.resolution}{result.voxel_spacing_mm ? ` (${result.voxel_spacing_mm.join('×')} mm)` : ''}</strong></span>
          )}
          {result.results?.mask_path && (
            <span>Mask: <strong>{result.results.mask_path.split('/').pop()}</strong></span>
          )}
        </div>
        {structures.length > 0 ? (
          <table className="result-structures-table">
            <thead>
              <tr>
                <th>Structure</th>
                <th>Voxels</th>
                {hasVolume && <th>Volume (cm³)</th>}
                <th>% of scan</th>
              </tr>
            </thead>
            <tbody>
              {structures.map((s, i) => (
                <tr key={i}>
                  <td>{s.name}</td>
                  <td>{s.voxel_count?.toLocaleString()}</td>
                  {hasVolume && <td>{s.volume_cm3 != null ? s.volume_cm3 : '—'}</td>}
                  <td>{s.volume_percentage?.toFixed(2)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : (
          <p className="task-pending-msg">No structures detected.</p>
        )}
      </div>
    );
  }

  if (task.task_type === 'cellpose') {
    if (result?.error) {
      return (
        <div className="task-result-inference">
          <div className="task-error">{result.error}</div>
        </div>
      );
    }
    return <CellposeResult task={task} result={result} />;
  }

  if (task.task_type === 'report') {
    const findings = result?.findings || [];
    const radlex = result?.radlex_template || {};
    const htmlReport = radlex.html_report;
    const allStructures = findings.flatMap(f => f.structures || []);

    return (
      <div className="task-result-report">
        <DraftBanner />
        {radlex.template_title && (
          <div className="report-template-header">
            <span className="report-template-title">{radlex.template_title}</span>
            {radlex.specialty && radlex.specialty !== 'general' && (
              <span className="report-specialty-badge">{radlex.specialty}</span>
            )}
            {radlex.applied_fields?.length > 0 && (
              <span className="report-fields-badge">{radlex.applied_fields.length} fields filled</span>
            )}
          </div>
        )}
        {allStructures.length > 0 && (
          <table className="result-structures-table">
            <thead>
              <tr><th>Structure</th><th>Volume</th><th>% of scan</th></tr>
            </thead>
            <tbody>
              {allStructures.map((s, i) => (
                <tr key={i}>
                  <td style={{textTransform: 'capitalize'}}>{s.name.replace(/_/g, ' ')}</td>
                  <td>{s.volume_cm3 != null ? `${s.volume_cm3} cm³` : `${s.voxel_count?.toLocaleString()} vox`}</td>
                  <td>{s.volume_percentage?.toFixed(2)}%</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {htmlReport && <ReportPreview html={htmlReport} narrative={radlex.narrative} />}
      </div>
    );
  }

  if (task.task_type === 'markdown_report') {
    return <MarkdownReportResult result={result} />;
  }

  if (task.task_type === 'fhir') {
    const { resource_type, resource_id, fhir_url, created_at } = result || {};
    const patientUrl = resource_type === 'Observation' && result?.subject_ref
      ? `https://hapi.fhir.org/baseR4/${result.subject_ref}`
      : null;
    return (
      <div className="task-result-report">
        <div className="report-template-header">
          <span className="report-template-title">FHIR {resource_type} - {resource_id}</span>
        </div>
        <div className="markdown-report-body" style={{ padding: '8px 0' }}>
          <p style={{ margin: '4px 0' }}>
            <strong>Resource:</strong> {resource_type}/{resource_id}
          </p>
          {created_at && (
            <p style={{ margin: '4px 0', fontSize: '0.8rem', color: 'var(--text-bright)' }}>
              Created: {new Date(created_at).toLocaleString()}
            </p>
          )}
          {fhir_url && (
            <p style={{ margin: '8px 0 4px' }}>
              <a href={fhir_url} target="_blank" rel="noreferrer" style={{ color: '#60a5fa' }}>
                View {resource_type} on HAPI FHIR
              </a>
            </p>
          )}
          {patientUrl && (
            <p style={{ margin: '4px 0' }}>
              <a href={patientUrl} target="_blank" rel="noreferrer" style={{ color: '#60a5fa' }}>
                View linked Patient on HAPI FHIR
              </a>
            </p>
          )}
        </div>
      </div>
    );
  }

  // Generic fallback
  return (
    <pre className="task-result-raw">{JSON.stringify(result, null, 2)}</pre>
  );
}

function MarkdownReportResult({ result }) {
  const content = result?.content || '';
  const filename = result?.filename || 'report.md';

  const handleDownload = () => {
    const blob = new Blob([content], { type: 'text/markdown' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div className="task-result-report">
      <DraftBanner />
      <div className="report-template-header">
        <span className="report-template-title">{filename}</span>
        <button className="report-preview-toggle" onClick={handleDownload}>Download</button>
      </div>
      <div className="markdown-report-body">
        <ReactMarkdown>{content}</ReactMarkdown>
      </div>
    </div>
  );
}

function ReportPreview({ html, narrative }) {
  const [open, setOpen] = useState(false);
  const [blobUrl, setBlobUrl] = useState(null);

  const toggle = () => {
    if (!open && !blobUrl) {
      const blob = new Blob([html], { type: 'text/html' });
      setBlobUrl(URL.createObjectURL(blob));
    }
    setOpen(v => !v);
  };

  useEffect(() => {
    return () => { if (blobUrl) URL.revokeObjectURL(blobUrl); };
  }, [blobUrl]);

  return (
    <div className="report-preview-container">
      <button className="report-preview-toggle" onClick={toggle}>
        {open ? 'Hide Template Preview' : 'Preview Template'}
      </button>
      {open && blobUrl && (
        <iframe
          className="report-preview-iframe"
          src={blobUrl}
          sandbox="allow-same-origin"
          title="Radiology Report"
        />
      )}
      {open && narrative && (
        <div className="report-narrative-below">
          {narrative.findings_narrative && (
            <div className="report-narrative-section">
              <h4>Findings</h4>
              <p>{narrative.findings_narrative}</p>
            </div>
          )}
          {narrative.impression && (
            <div className="report-narrative-section">
              <h4>Impression</h4>
              <p>{narrative.impression}</p>
            </div>
          )}
          {narrative.recommendations && (
            <div className="report-narrative-section">
              <h4>Recommendations</h4>
              <p>{narrative.recommendations}</p>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function CellposeResult({ task, result }) {
  const [view, setView] = useState('overlay'); // 'original' | 'mask' | 'overlay'
  const token = getToken();

  const makeUrl = (path) =>
    path
      ? `${API_URL}/api/files/image?path=${encodeURIComponent(path)}${token ? `&token=${encodeURIComponent(token)}` : ''}`
      : null;

  const originalUrl = makeUrl(task.input_data?.image_path);
  const maskUrl = makeUrl(result?.mask_path);
  const overlayUrl = makeUrl(result?.output_path);

  const views = [
    { key: 'original', label: 'Original', url: originalUrl },
    { key: 'mask', label: 'Mask', url: maskUrl },
    { key: 'overlay', label: 'Overlay', url: overlayUrl },
  ].filter(v => v.url);

  const activeUrl = views.find(v => v.key === view)?.url || views[0]?.url;

  return (
    <div className="task-result-inference">
      <div className="result-meta-row">
        <span>Cells detected: <strong>{result?.cells_detected ?? '—'}</strong></span>
        <span>Model: <strong>{task.input_data?.model_type || '—'}</strong></span>
        {result?.diameter != null && (
          <span>Diameter: <strong>{result.diameter.toFixed(1)} px</strong></span>
        )}
      </div>
      {result?.mask_shape && (
        <div className="task-inference-summary-row">
          <span className="task-summary-label">Mask shape</span>
          <span className="task-summary-value">{result.mask_shape.join(' × ')}</span>
        </div>
      )}
      {views.length > 0 && (
        <div style={{ marginTop: '1rem' }}>
          <div className="image-view-toggle">
            {views.map(v => (
              <button
                key={v.key}
                className={`image-view-btn ${view === v.key ? 'active' : ''}`}
                onClick={() => setView(v.key)}
              >
                {v.label}
              </button>
            ))}
          </div>
          <img
            src={activeUrl}
            alt={view}
            style={{ width: '100%', maxWidth: '500px', borderRadius: '6px', border: '1px solid var(--border)', display: 'block', marginTop: '0.5rem' }}
          />
        </div>
      )}
    </div>
  );
}

export default Results;
