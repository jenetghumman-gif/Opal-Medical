async function loadImage() {
  const status = document.querySelector("#patient-status");
  const image = document.querySelector("#study-image");
  const grant = new URLSearchParams(location.hash.slice(1));
  const id = encodeURIComponent(grant.get("id") || "unknown");
  const token = grant.get("token") || "";
  try {
    const response = await fetch(`/shares/${id}/image`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: "no-store",
    });
    if (response.status === 403) {
      status.textContent = "Access denied. Ask your clinician for an active link.";
      return;
    }
    if (!response.ok) throw new Error("Image request failed");
    const url = URL.createObjectURL(await response.blob());
    image.src = url;
    try {
      await image.decode();
      image.hidden = false;
      status.textContent = "Access granted.";
    } finally {
      URL.revokeObjectURL(url);
    }
  } catch {
    status.textContent = "The image could not be displayed. Check the link and try again.";
  }
}

loadImage();
