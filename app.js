// OmniSave Production Frontend Logic (Live Railway Connected)
const API_BASE = window.location.origin.includes('http')
  ? window.location.origin
  : 'https://omnisave-video-downloader-production.up.railway.app';

let currentVideoData = null;

document.addEventListener('DOMContentLoaded', () => {
  lucide.createIcons();
  checkCookiesStatus();

  const urlInput = document.getElementById('video-url');
  const clearBtn = document.getElementById('clear-btn');

  if (urlInput && clearBtn) {
    urlInput.addEventListener('input', () => {
      if (urlInput.value.trim().length > 0) {
        clearBtn.classList.remove('hidden');
      } else {
        clearBtn.classList.add('hidden');
      }
    });
  }
});

async function checkCookiesStatus() {
  try {
    const res = await fetch(`${API_BASE}/api/cookies/status`);
    if (!res.ok) return;
    const data = await res.json();
    const badge = document.getElementById('cookie-status-text');
    const dot = document.getElementById('cookie-status-dot');
    if (badge && dot) {
      if (data.configured) {
        badge.innerText = 'YT Cookies Active';
        dot.className = 'w-2 h-2 rounded-full bg-emerald-400';
      } else {
        badge.innerText = 'YT Cookies Setup';
        dot.className = 'w-2 h-2 rounded-full bg-amber-400';
      }
    }
  } catch (e) {
    // ignore status check error
  }
}

function openCookieModal() {
  const modal = document.getElementById('cookie-modal');
  if (modal) {
    modal.classList.remove('hidden');
    lucide.createIcons();
  }
}

function closeCookieModal() {
  const modal = document.getElementById('cookie-modal');
  if (modal) {
    modal.classList.add('hidden');
  }
}

async function saveCookies() {
  const input = document.getElementById('cookie-textarea');
  const msgBox = document.getElementById('cookie-save-msg');
  if (!input || !input.value.trim()) {
    alert('Bara-e-karam YouTube cookies paste karein.');
    return;
  }
  try {
    const res = await fetch(`${API_BASE}/api/cookies`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cookies: input.value.trim() })
    });
    const data = await res.json();
    if (!res.ok) {
      throw new Error(data.detail || 'Cookies save nahi ho sakein.');
    }
    if (data.status === 'warning') {
      if (msgBox) {
        msgBox.className = 'text-xs text-amber-300 bg-amber-500/20 border border-amber-500/40 p-2.5 rounded-lg font-medium mt-2 leading-relaxed';
        msgBox.innerText = data.message;
        msgBox.classList.remove('hidden');
      }
      return;
    }
    if (msgBox) {
      msgBox.className = 'text-xs text-emerald-400 font-medium mt-2';
      msgBox.innerText = data.message || 'Cookies saved!';
      msgBox.classList.remove('hidden');
    }
    await checkCookiesStatus();
    setTimeout(() => {
      closeCookieModal();
      const urlInput = document.getElementById('video-url');
      if (urlInput && urlInput.value.trim()) {
        fetchVideoInfo();
      }
    }, 900);
  } catch (err) {
    if (msgBox) {
      msgBox.className = 'text-xs text-red-400 font-medium mt-2';
      msgBox.innerText = err.message;
      msgBox.classList.remove('hidden');
    }
  }
}

async function clearCookies() {
  try {
    await fetch(`${API_BASE}/api/cookies`, { method: 'DELETE' });
    const input = document.getElementById('cookie-textarea');
    if (input) input.value = '';
    await checkCookiesStatus();
    closeCookieModal();
  } catch (e) {}
}

async function pasteClipboard() {
  try {
    const text = await navigator.clipboard.readText();
    if (text) {
      const input = document.getElementById('video-url');
      input.value = text.trim();
      document.getElementById('clear-btn').classList.remove('hidden');
      input.focus();
    }
  } catch (err) {
    alert('Clipboard read permission denied. Please paste manually (Ctrl+V).');
  }
}

function clearInput() {
  const input = document.getElementById('video-url');
  input.value = '';
  document.getElementById('clear-btn').classList.add('hidden');
  document.getElementById('error-card').classList.add('hidden');
  document.getElementById('result-card').classList.add('hidden');
  input.focus();
}

function switchTab(type) {
  const videoBtn = document.getElementById('tab-video-btn');
  const audioBtn = document.getElementById('tab-audio-btn');
  const videoFormats = document.getElementById('video-formats');
  const audioFormats = document.getElementById('audio-formats');

  if (type === 'video') {
    videoBtn.className = 'px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition';
    audioBtn.className = 'px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition';
    videoFormats.classList.remove('hidden');
    audioFormats.classList.add('hidden');
  } else {
    audioBtn.className = 'px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition';
    videoBtn.className = 'px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition';
    audioFormats.classList.remove('hidden');
    videoFormats.classList.add('hidden');
  }
}

function detectPlatform(url) {
  const u = url.toLowerCase();
  if (u.includes('youtube.com') || u.includes('youtu.be')) {
    return { name: 'YouTube', color: 'bg-red-600' };
  }
  if (u.includes('tiktok.com')) {
    return { name: 'TikTok', color: 'bg-emerald-600' };
  }
  if (u.includes('instagram.com')) {
    return { name: 'Instagram', color: 'bg-gradient-to-r from-purple-500 to-pink-500' };
  }
  if (u.includes('facebook.com') || u.includes('fb.watch')) {
    return { name: 'Facebook', color: 'bg-blue-600' };
  }
  return { name: 'Social Video', color: 'bg-indigo-600' };
}

async function fetchVideoInfo() {
  const urlInput = document.getElementById('video-url');
  const url = urlInput.value.trim();
  const errorCard = document.getElementById('error-card');
  const resultCard = document.getElementById('result-card');
  const btnSpinner = document.getElementById('btn-spinner');
  const btnText = document.getElementById('btn-text');
  const btnIcon = document.getElementById('btn-icon');

  if (!url) {
    showError('Bara-e-karam koi valid video URL paste karein.');
    return;
  }

  errorCard.classList.add('hidden');
  resultCard.classList.add('hidden');
  btnSpinner.classList.remove('hidden');
  btnIcon.classList.add('hidden');
  btnText.innerText = 'Extracting...';

  try {
    const response = await fetch(`${API_BASE}/api/info?url=${encodeURIComponent(url)}`, {
      method: 'GET',
      headers: { 'Accept': 'application/json' }
    });

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error(errData.detail || `Server error (${response.status}): Video extract nahi ho saki.`);
    }

    const data = await response.json();
    currentVideoData = data;
    renderVideoResult(data, url);

  } catch (error) {
    console.error('API Error:', error);
    showError(error.message || 'Server se connection establish nahi ho saka. Barah-e-karam link check karein.');
  } finally {
    btnSpinner.classList.add('hidden');
    btnIcon.classList.remove('hidden');
    btnText.innerText = 'Download Now';
  }
}

function renderVideoResult(data, sourceUrl) {
  const resultCard = document.getElementById('result-card');
  const platform = detectPlatform(sourceUrl);

  document.getElementById('res-thumbnail').src = data.thumbnail || 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600&auto=format&fit=crop';
  document.getElementById('res-title').innerText = data.title || 'Extracted Social Video';
  document.getElementById('res-author').innerText = data.uploader || 'Creator';
  document.getElementById('res-duration').innerText = formatDuration(data.duration);

  const badge = document.getElementById('res-platform-badge');
  badge.className = `absolute top-2 left-2 px-2.5 py-0.5 rounded-md text-[11px] font-bold uppercase tracking-wider text-white flex items-center gap-1 ${platform.color}`;
  document.getElementById('res-platform-text').innerText = platform.name;

  const videoContainer = document.getElementById('video-formats');
  videoContainer.innerHTML = '';

  const formats = data.video_formats && data.video_formats.length > 0 ? data.video_formats : [
    { quality: 'Best Quality (Original)', ext: 'MP4', format_id: 'best', size: 'HD', note: 'Original' }
  ];

  formats.forEach(f => {
    const item = document.createElement('div');
    item.className = 'flex items-center justify-between p-3 rounded-xl bg-dark-800/90 border border-gray-700/60 hover:border-blue-500/50 transition';
    item.innerHTML = `
      <div class="flex items-center space-x-3">
        <span class="px-2 py-0.5 rounded text-[11px] font-bold bg-blue-500/20 text-blue-400 border border-blue-500/30">
          ${f.ext || 'MP4'}
        </span>
        <div>
          <div class="font-semibold text-sm text-gray-200 flex items-center gap-2">
            ${f.quality}
            ${f.note ? `<span class="text-[10px] text-gray-400 font-normal px-1.5 py-0.2 bg-gray-700 rounded">${f.note}</span>` : ''}
          </div>
          <div class="text-xs text-gray-400">${f.size || 'Auto'}</div>
        </div>
      </div>
      <button 
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'video', this)" 
        class="px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold rounded-lg flex items-center gap-1.5 shadow-md shadow-blue-600/20 transition cursor-pointer"
      >
        <i data-lucide="download" class="w-3.5 h-3.5"></i>
        <span>Download</span>
      </button>
    `;
    videoContainer.appendChild(item);
  });

  const audioContainer = document.getElementById('audio-formats');
  audioContainer.innerHTML = '';

  const audioFormats = data.audio_formats && data.audio_formats.length > 0 ? data.audio_formats : [
    { quality: 'High Quality (320 kbps)', ext: 'MP3', format_id: 'bestaudio/best', size: 'Audio' }
  ];

  audioFormats.forEach(f => {
    const item = document.createElement('div');
    item.className = 'flex items-center justify-between p-3 rounded-xl bg-dark-800/90 border border-gray-700/60 hover:border-violet-500/50 transition';
    item.innerHTML = `
      <div class="flex items-center space-x-3">
        <span class="px-2 py-0.5 rounded text-[11px] font-bold bg-purple-500/20 text-purple-400 border border-purple-500/30">
          ${f.ext || 'MP3'}
        </span>
        <div>
          <div class="font-semibold text-sm text-gray-200">${f.quality}</div>
          <div class="text-xs text-gray-400">${f.size || 'Auto'}</div>
        </div>
      </div>
      <button 
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'audio', this)" 
        class="px-4 py-2 bg-gradient-to-r from-purple-600 to-indigo-600 hover:from-purple-500 hover:to-indigo-500 text-white text-xs font-semibold rounded-lg flex items-center gap-1.5 shadow-md shadow-purple-600/20 transition cursor-pointer"
      >
        <i data-lucide="download" class="w-3.5 h-3.5"></i>
        <span>Download MP3</span>
      </button>
    `;
    audioContainer.appendChild(item);
  });

  resultCard.classList.remove('hidden');
  lucide.createIcons();
  resultCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function downloadMedia(encodedUrl, formatId, type, btnElement) {
  if (btnElement) {
    const originalContent = btnElement.innerHTML;
    btnElement.disabled = true;
    btnElement.classList.add('opacity-75');
    btnElement.innerHTML = `
      <div class="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin"></div>
      <span>Starting...</span>
    `;

    setTimeout(() => {
      btnElement.disabled = false;
      btnElement.classList.remove('opacity-75');
      btnElement.innerHTML = originalContent;
      lucide.createIcons();
    }, 4500);
  }

  const downloadUrl = `${API_BASE}/api/download?url=${encodedUrl}&format_id=${encodeURIComponent(formatId)}&type=${type}`;
  window.location.href = downloadUrl;
}

function showError(msg) {
  const errorCard = document.getElementById('error-card');
  const errorMsg = document.getElementById('error-msg');
  const cookieFixBtn = document.getElementById('error-cookie-btn');
  errorMsg.innerText = msg;
  if (cookieFixBtn) {
    if (msg.toLowerCase().includes('bot') || msg.toLowerCase().includes('cookies') || msg.toLowerCase().includes('sign in')) {
      cookieFixBtn.classList.remove('hidden');
    } else {
      cookieFixBtn.classList.add('hidden');
    }
  }
  errorCard.classList.remove('hidden');
  errorCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function formatDuration(sec) {
  if (!sec) return '00:00';
  const mins = Math.floor(sec / 60);
  const remainder = Math.floor(sec % 60);
  return `${mins.toString().padStart(2, '0')}:${remainder.toString().padStart(2, '0')}`;
}
