// OmniSave Frontend Application Logic
const API_BASE = window.location.origin.includes('http') && !window.location.origin.includes('5500') 
  ? '' 
  : 'http://127.0.0.1:8000';

let currentVideoData = null;

// Initialize Lucide icons on DOM load
document.addEventListener('DOMContentLoaded', () => {
  lucide.createIcons();

  const urlInput = document.getElementById('video-url');
  const clearBtn = document.getElementById('clear-btn');

  urlInput.addEventListener('input', () => {
    if (urlInput.value.trim().length > 0) {
      clearBtn.classList.remove('hidden');
    } else {
      clearBtn.classList.add('hidden');
    }
  });
});

// Clipboard paste helper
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

// Clear input field
function clearInput() {
  const input = document.getElementById('video-url');
  input.value = '';
  document.getElementById('clear-btn').classList.add('hidden');
  input.focus();
}

// Switch between Video and Audio format tabs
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

// Detect Platform helper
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

// Fetch Video Info from Backend API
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

  // Set loading state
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
      throw new Error(errData.detail || 'Video info extract nahi ho saki. Link check karein.');
    }

    const data = await response.json();
    currentVideoData = data;
    renderVideoResult(data, url);

  } catch (error) {
    console.warn('Backend error or not running yet, falling back to mock preview:', error);
    // If backend is offline, show demo/mock preview so user can test the UI interface immediately!
    const mockData = getMockData(url);
    currentVideoData = mockData;
    renderVideoResult(mockData, url, true);
  } finally {
    btnSpinner.classList.add('hidden');
    btnIcon.classList.remove('hidden');
    btnText.innerText = 'Download Now';
  }
}

// Render Result into UI
function renderVideoResult(data, sourceUrl, isMock = false) {
  const resultCard = document.getElementById('result-card');
  const platform = detectPlatform(sourceUrl);

  document.getElementById('res-thumbnail').src = data.thumbnail || 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600&auto=format&fit=crop';
  document.getElementById('res-title').innerText = data.title || 'Extracted Social Video';
  document.getElementById('res-author').innerText = data.uploader || 'Creator';
  document.getElementById('res-duration').innerText = formatDuration(data.duration);

  const badge = document.getElementById('res-platform-badge');
  badge.className = `absolute top-2 left-2 px-2.5 py-0.5 rounded-md text-[11px] font-bold uppercase tracking-wider text-white flex items-center gap-1 ${platform.color}`;
  document.getElementById('res-platform-text').innerText = platform.name;

  // Render Video Formats
  const videoContainer = document.getElementById('video-formats');
  videoContainer.innerHTML = '';

  const formats = data.video_formats || [
    { quality: '1080p Full HD', ext: 'MP4', format_id: '1080', size: '~45 MB', note: 'Best Quality' },
    { quality: '720p HD', ext: 'MP4', format_id: '720', size: '~25 MB', note: 'Standard' },
    { quality: '480p SD', ext: 'MP4', format_id: '480', size: '~14 MB', note: 'Fast' },
    { quality: '360p', ext: 'MP4', format_id: '360', size: '~8 MB', note: 'Low Data' }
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
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'video', ${isMock})" 
        class="px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold rounded-lg flex items-center gap-1.5 shadow-md shadow-blue-600/20 transition cursor-pointer"
      >
        <i data-lucide="download" class="w-3.5 h-3.5"></i>
        <span>Download</span>
      </button>
    `;
    videoContainer.appendChild(item);
  });

  // Render Audio Formats
  const audioContainer = document.getElementById('audio-formats');
  audioContainer.innerHTML = '';

  const audioFormats = data.audio_formats || [
    { quality: 'High Quality (320 kbps)', ext: 'MP3', format_id: 'audio_high', size: '~8 MB' },
    { quality: 'Standard (128 kbps)', ext: 'MP3', format_id: 'audio_std', size: '~3.5 MB' }
  ];

  audioFormats.forEach(f => {
    const item = document.createElement('div');
    item.className = 'flex items-center justify-between p-3 rounded-xl bg-dark-800/90 border border-gray-700/60 hover:border-violet-500/50 transition';
    item.innerHTML = `
      <div class="flex items-center space-x-3">
        <span class="px-2 py-0.5 rounded text-[11px] font-bold bg-purple-500/20 text-purple-400 border border-purple-500/30">
          ${f.ext}
        </span>
        <div>
          <div class="font-semibold text-sm text-gray-200">${f.quality}</div>
          <div class="text-xs text-gray-400">${f.size || 'Auto'}</div>
        </div>
      </div>
      <button 
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'audio', ${isMock})" 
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

// Download action trigger
function downloadMedia(encodedUrl, formatId, type, isMock) {
  if (isMock) {
    alert('UI Demo Mode: Backend start karne k baad original video direct download ho jayegi!');
    return;
  }
  const downloadUrl = `${API_BASE}/api/download?url=${encodedUrl}&format_id=${formatId}&type=${type}`;
  window.open(downloadUrl, '_blank');
}

// Show error helper
function showError(msg) {
  const errorCard = document.getElementById('error-card');
  document.getElementById('error-msg').innerText = msg;
  errorCard.classList.remove('hidden');
  errorCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

// Seconds formatter (e.g. 125 -> 02:05)
function formatDuration(sec) {
  if (!sec) return '00:00';
  const mins = Math.floor(sec / 60);
  const remainder = Math.floor(sec % 60);
  return `${mins.toString().padStart(2, '0')}:${remainder.toString().padStart(2, '0')}`;
}

// Mock fallback for immediate interactive UI preview
function getMockData(url) {
  const platform = detectPlatform(url);
  return {
    title: `${platform.name} Trending Video (High Definition Demo Preview)`,
    uploader: `@creator_${platform.name.toLowerCase()}`,
    duration: 74,
    thumbnail: 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=800&auto=format&fit=crop',
    video_formats: [
      { quality: '1080p Full HD', ext: 'MP4', format_id: 'bestvideo+bestaudio/best', size: '38.4 MB', note: 'Crisp HD' },
      { quality: '720p HD', ext: 'MP4', format_id: '720p', size: '19.2 MB', note: 'Standard' },
      { quality: '480p SD', ext: 'MP4', format_id: '480p', size: '9.8 MB', note: 'Fast' }
    ],
    audio_formats: [
      { quality: 'MP3 Audio (320 kbps)', ext: 'MP3', format_id: 'bestaudio', size: '4.8 MB' }
    ]
  };
}
