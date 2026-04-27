import { useState } from 'react';

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '/api/v1').replace(/\/$/, '');
const API_KEY = (import.meta.env.VITE_API_KEY || '').trim();

async function apiRequest(path, options = {}) {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(API_KEY ? { 'X-API-Key': API_KEY } : {}),
      ...(options.headers || {}),
    },
  });

  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const message = data?.detail || data?.message || `Request failed with ${response.status}`;
    throw new Error(message);
  }

  return data;
}

function App() {
  const [goal, setGoal] = useState('');
  const [filename, setFilename] = useState('run_automation');
  const [recordingId, setRecordingId] = useState(null);
  const [status, setStatus] = useState('idle');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');

  const startRecording = async () => {
    try {
      setError('');
      setStatus('recording');
      const data = await apiRequest('/recording/start', {
        method: 'POST',
        body: JSON.stringify({ goal }),
      });

      if (data.status === 'already_recording') {
        setError('A recording session is already active on the backend.');
      }
    } catch (err) {
      setStatus('idle');
      setError(err.message);
    }
  };

  const stopRecording = async () => {
    try {
      setError('');
      const data = await apiRequest('/recording/stop', {
        method: 'POST',
        body: JSON.stringify({ filename }),
      });

      if (data.status === 'stopped') {
        setRecordingId(data.recording_id);
        setStatus('stopped');
      }
    } catch (err) {
      setStatus('recording');
      setError(err.message);
    }
  };

  const processRecording = async () => {
    if (!recordingId) {
      setError('No recording is available to generate from.');
      return;
    }

    try {
      setError('');
      setStatus('generating');
      const genData = await apiRequest('/recording/generate', {
        method: 'POST',
        body: JSON.stringify({
          recording_id: recordingId,
          goal,
          filename,
        }),
      });
      setResult(genData);
      setStatus('finished');
    } catch (err) {
      setStatus('stopped');
      setError(err.message);
    }
  };

  const reset = () => {
    setStatus('idle');
    setResult(null);
    setGoal('');
    setFilename('run_automation');
    setRecordingId(null);
    setError('');
  };

  return (
    <div className="card">
      <header>
        <div className={`status-badge ${status === 'recording' ? 'status-recording' : 'status-idle'}`}>
          {status.charAt(0).toUpperCase() + status.slice(1)}
        </div>
        <h1>Browser Skills</h1>
        <p className="subtitle">Record a browser session and generate a reusable Python automation script.</p>
      </header>

      <main>
        {error && <div className="error-banner">{error}</div>}

        {status === 'idle' && (
          <div className="fadeIn">
            <div className="form-group">
              <label htmlFor="goal">1. Define Your Goal</label>
              <input
                id="goal"
                type="text"
                placeholder="e.g., Search for DeepMind events on Google"
                value={goal}
                onChange={(e) => setGoal(e.target.value)}
              />
            </div>
            <div className="form-group">
              <label htmlFor="filename">2. Script Filename</label>
              <input
                id="filename"
                type="text"
                placeholder="e.g., download_report"
                value={filename}
                onChange={(e) => setFilename(e.target.value)}
              />
            </div>
            <div className="controls" style={{ marginTop: '1.5rem' }}>
              <button
                className="btn-start"
                onClick={startRecording}
                disabled={!goal || !filename}
                style={{ gridColumn: 'span 3' }}
              >
                <span>▶</span> Start Recording
              </button>
            </div>
          </div>
        )}

        {status === 'recording' && (
          <div className="form-group fadeIn">
            <p style={{ marginBottom: '1rem', color: 'var(--success)' }}>
              Recording is active. Use the Playwright browser session, then stop when the flow is complete.
            </p>
            <div className="controls">
              <button
                className="btn-stop"
                onClick={stopRecording}
                style={{ gridColumn: 'span 3' }}
              >
                <span>■</span> Stop Recording
              </button>
            </div>
          </div>
        )}

        {status === 'stopped' && (
          <div className="form-group fadeIn">
            <p style={{ marginBottom: '1rem', color: 'var(--primary)' }}>
              Recording captured. Ready to generate <code>{filename}.py</code>
            </p>
            <div className="controls">
              <button
                className="btn-start"
                onClick={processRecording}
                style={{ gridColumn: 'span 3', background: 'var(--success)' }}
              >
                <span>✨</span> Process & Generate Code
              </button>
            </div>
          </div>
        )}

        {status === 'generating' && (
          <div className="result-area">
            <p className="pulse">Gemini is analyzing the trace and writing the script.</p>
          </div>
        )}

        {status === 'finished' && result && (
          <div className="result-area fadeIn">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h3>Task Complete</h3>
              <button
                onClick={reset}
                className="copy-btn"
                style={{ background: 'rgba(255,255,255,0.1)', padding: '0.5rem 1rem', borderRadius: '0.5rem' }}
              >
                New Task
              </button>
            </div>

            <div style={{ background: 'rgba(34, 197, 94, 0.1)', padding: '1rem', borderRadius: '0.75rem', marginTop: '1rem', border: '1px solid rgba(34, 197, 94, 0.2)' }}>
              <p style={{ fontSize: '0.9rem', color: 'var(--success)', fontWeight: '600' }}>Summary</p>
              <p style={{ fontSize: '0.95rem', marginTop: '0.25rem' }}>{result.logic_summary}</p>
            </div>

            <div className="command-box">
              <span className="command-text">{result.run_command}</span>
              <button className="copy-btn" onClick={() => navigator.clipboard.writeText(result.run_command)}>
                Copy Command
              </button>
            </div>

            <div className="command-box" style={{ marginTop: '0.75rem' }}>
              <span className="command-text">{result.download_url}</span>
              <button className="copy-btn" onClick={() => navigator.clipboard.writeText(`${window.location.origin}${result.download_url}`)}>
                Copy Download URL
              </button>
            </div>

            <pre>
              <code>{result.code}</code>
            </pre>
          </div>
        )}
      </main>
    </div>
  );
}

export default App;
