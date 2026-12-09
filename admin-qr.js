let decoderPromise;

function loadDecoder() {
  if (!decoderPromise) {
    decoderPromise = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = '/assets/jsqr.js';
      script.onload = () => {
        if (typeof window.jsQR === 'function') resolve(window.jsQR);
        else reject(new Error('QR-Erkennung nicht verfügbar.'));
      };
      script.onerror = () => {
        script.remove();
        reject(new Error('QR-Erkennung nicht verfügbar.'));
      };
      document.head.append(script);
    }).catch(error => {
      decoderPromise = undefined;
      throw error;
    });
  }
  return decoderPromise;
}

export function startQrScanner(root, signal, onScan) {
  const preview = root.querySelector('.qr-preview');
  const video = preview.querySelector('video');
  const status = root.querySelector('[role="status"]');
  const camera = root.querySelector('#qr-camera');
  const photo = root.querySelector('#qr-photo');
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d', { willReadFrequently: true });
  let operation = 0;
  let stream;
  let frame;

  function tell(message) {
    if (status.textContent !== message) status.textContent = message;
  }

  function stopCamera() {
    operation++;
    cancelAnimationFrame(frame);
    stream?.getTracks().forEach(track => track.stop());
    stream = undefined;
    video.srcObject = null;
    preview.hidden = true;
    camera.hidden = false;
  }

  function readImage(source, width, height, maxEdge, decoder) {
    const scale = Math.min(1, maxEdge / Math.max(width, height));
    canvas.width = Math.max(1, Math.round(width * scale));
    canvas.height = Math.max(1, Math.round(height * scale));
    context.drawImage(source, 0, 0, canvas.width, canvas.height);
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height);
    return decoder(pixels.data, pixels.width, pixels.height)?.data;
  }

  async function openCamera() {
    stopCamera();
    const current = operation;
    camera.hidden = true;
    tell('Kamera wird geöffnet …');
    if (!navigator.mediaDevices?.getUserMedia) {
      stopCamera();
      tell('Die Kamera braucht eine sichere HTTPS-Verbindung. Du kannst ein Foto auswählen.');
      return;
    }
    try {
      const decoder = await loadDecoder();
      if (current !== operation) return;
      const opened = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
      });
      if (current !== operation) {
        opened.getTracks().forEach(track => track.stop());
        return;
      }
      stream = opened;
      stream.getVideoTracks()[0]?.addEventListener('ended', () => {
        if (current !== operation) return;
        stopCamera();
        tell('Die Kamera wurde getrennt. Öffne sie erneut oder wähle ein Foto.');
      }, { once: true });
      preview.hidden = false;
      video.srcObject = stream;
      await video.play();
      if (current !== operation) return;
      tell('Halte den Baum-QR-Code in den Rahmen.');
      let nextFrame = 0;
      let previousCode;
      const scan = async time => {
        if (current !== operation) return;
        if (time >= nextFrame && video.readyState >= 2 && video.videoWidth) {
          nextFrame = time + 130;
          const code = readImage(video, video.videoWidth, video.videoHeight, 800, decoder);
          const changed = code && code !== previousCode;
          previousCode = code;
          if (changed) {
            const problem = await onScan(code, () => current === operation);
            if (current === operation && problem) tell(problem);
          }
        }
        if (current === operation) frame = requestAnimationFrame(scan);
      };
      frame = requestAnimationFrame(scan);
    } catch (error) {
      if (current !== operation) return;
      stopCamera();
      tell(error.name === 'NotAllowedError'
        ? 'Der Kamerazugriff wurde abgelehnt. Erlaube ihn im Browser oder wähle ein Foto.'
        : 'Die Kamera ist gerade nicht verfügbar. Öffne sie erneut oder wähle ein Foto.');
    }
  }

  async function scanPhoto() {
    const file = photo.files[0];
    if (!file) return;
    photo.value = '';
    stopCamera();
    const current = operation;
    tell('Foto wird gelesen …');
    const url = URL.createObjectURL(file);
    try {
      const image = new Image();
      image.src = url;
      const [decoder] = await Promise.all([loadDecoder(), image.decode()]);
      if (current !== operation) return;
      const code = readImage(image, image.naturalWidth, image.naturalHeight, 1600, decoder);
      const problem = code ? await onScan(code, () => current === operation) : 'Auf diesem Foto wurde kein QR-Code erkannt.';
      if (current === operation && problem) tell(problem);
    } catch {
      if (current === operation) tell('Das Foto konnte nicht gelesen werden. Wähle ein anderes Bild.');
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  signal.addEventListener('abort', stopCamera, { once: true });
  camera.addEventListener('click', openCamera, { signal });
  root.querySelector('#qr-choose-photo').addEventListener('click', () => photo.click(), { signal });
  photo.addEventListener('change', scanPhoto, { signal });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden) return;
    stopCamera();
    tell('Öffne die Kamera, um weiter zu scannen.');
  }, { signal });
  openCamera();
}
