"use strict";

window.createSegmentationReview = function (run, result) {
  const panel = document.createElement("section");
  panel.className = "segmentation-review";
  if (result.artifacts_version !== 1) {
    panel.append(analysisNode("p", "This older run did not save segmentation masks. Run SAM 3 again to inspect and review its proposals.", "legacy-notice"));
    return panel;
  }
  let frameIndex = 0;
  let proposalIndex = 0;
  let reviews = new Map();
  let frameReady = false;
  let maskReady = false;
  let saving = false;
  let frameImage = null;
  let maskImage = null;

  panel.append(analysisNode("h3", "Review segmentations"));
  panel.append(analysisNode("p", "The coloured area is the selected SAM 3 mask on the exact sampled frame. Accept or reject each proposal; these decisions do not change the model prediction.", "muted"));
  const toolbar = document.createElement("div");
  toolbar.className = "segmentation-toolbar";
  const label = analysisNode("label", "Sampled frame ");
  const frameSelect = document.createElement("select");
  frameSelect.setAttribute("aria-label", "Sampled frame");
  result.samples.forEach((sample, index) => {
    const option = analysisNode("option", analysisTime(sample.timestamp_s) + " · " + sample.objects.length + " proposals");
    option.value = index;
    frameSelect.append(option);
  });
  label.append(frameSelect);
  const previous = analysisNode("button", "Previous", "secondary");
  const next = analysisNode("button", "Next", "secondary");
  previous.type = next.type = "button";
  toolbar.append(label, previous, next);
  panel.append(toolbar);

  const workspace = document.createElement("div");
  workspace.className = "segmentation-workspace";
  const viewer = document.createElement("div");
  const imageArea = document.createElement("div");
  imageArea.className = "segmentation-image";
  const toggleLabel = analysisNode("label", "");
  toggleLabel.className = "mask-toggle";
  const toggle = document.createElement("input");
  toggle.type = "checkbox";
  toggle.checked = true;
  toggleLabel.append(toggle, document.createTextNode(" Show selected mask"));
  toggle.addEventListener("change", () => { if (maskImage) maskImage.hidden = !toggle.checked; });
  viewer.append(imageArea, toggleLabel);
  const sidebar = document.createElement("div");
  const proposals = document.createElement("div");
  proposals.className = "proposal-list";
  proposals.setAttribute("aria-label", "Model proposals");
  const selectedLabel = analysisNode("p", "", "selected-proposal");
  const stateLabel = analysisNode("p", "", "review-decision");
  const actions = document.createElement("div");
  actions.className = "review-actions";
  const buttons = {};
  for (const [decision, text] of [["accepted", "Accept"], ["rejected", "Reject"], ["unreviewed", "Reset to unreviewed"]]) {
    const button = analysisNode("button", text, decision === "accepted" ? "" : "secondary");
    button.type = "button";
    button.addEventListener("click", () => saveDecision(decision));
    buttons[decision] = button;
    actions.append(button);
  }
  const message = analysisNode("p", "", "status");
  message.setAttribute("role", "status");
  const speciesArea = document.createElement("div");
  sidebar.append(proposals, selectedLabel, stateLabel, actions, message, speciesArea);
  workspace.append(viewer, sidebar);
  panel.append(workspace);
  const totals = analysisNode("p", "", "muted");
  panel.append(totals);

  function selection() { return result.samples[frameIndex].objects[proposalIndex]; }
  function decisionFor(proposal) { return reviews.get(proposal.proposal_id)?.decision || "unreviewed"; }

  function paint() {
    proposals.replaceChildren();
    const sample = result.samples[frameIndex];
    sample.objects.forEach((proposal, index) => {
      const decision = decisionFor(proposal);
      const button = analysisNode("button", proposal.prompt + " " + (index + 1) + " · score " + proposal.score.toFixed(2) + " · " + decision, "proposal " + decision);
      button.type = "button";
      button.dataset.proposalId = proposal.proposal_id;
      button.setAttribute("aria-pressed", String(index === proposalIndex));
      button.addEventListener("click", () => { proposalIndex = index; showMask(); });
      proposals.append(button);
    });
    const proposal = selection();
    selectedLabel.textContent = proposal ? "Selected: " + proposal.prompt + " " + (proposalIndex + 1) : "No model proposals on this frame.";
    stateLabel.textContent = proposal ? "Review: " + decisionFor(proposal) : "This sample is still available for visual inspection.";
    actions.hidden = !proposal;
    toggleLabel.hidden = !proposal;
    for (const button of Object.values(buttons)) button.disabled = saving || !proposal || !frameReady || !maskReady;
    if (proposal) {
      for (const [decision, button] of Object.entries(buttons)) button.setAttribute("aria-pressed", String(decisionFor(proposal) === decision));
    }
    const all = result.samples.flatMap(sample => sample.objects);
    const accepted = all.filter(object => decisionFor(object) === "accepted").length;
    const rejected = all.filter(object => decisionFor(object) === "rejected").length;
    totals.textContent = accepted + " accepted · " + rejected + " rejected · " + (all.length - accepted - rejected) + " unreviewed proposals in this run. These are not distinct-animal counts.";
  }

  function showMask() {
    speciesArea.replaceChildren();
    const selected = selection();
    if (selected?.prompt === "fish" && window.createSpeciesPanel) speciesArea.append(window.createSpeciesPanel(run, selected));
    maskReady = false;
    message.textContent = "";
    message.classList.remove("error");
    maskImage?.remove();
    maskImage = null;
    const proposal = selection();
    if (proposal) {
      const id = proposal.proposal_id;
      const image = new Image();
      image.className = "segmentation-mask";
      image.alt = "SAM 3 segmentation for " + proposal.prompt + " " + (proposalIndex + 1);
      image.hidden = !toggle.checked;
      image.onload = () => {
        if (selection()?.proposal_id !== id || maskImage !== image) return;
        maskReady = true;
        if (proposal.mask_area_pixels === 0) message.textContent = "The model returned an empty mask for this proposal.";
        paint();
      };
      image.onerror = () => {
        if (maskImage !== image) return;
        message.textContent = "Could not load this mask. Refresh to try again.";
        message.classList.add("error");
        paint();
      };
      maskImage = image;
      image.src = "/api/analyses/" + run.id + "/proposals/" + id + "/mask";
      imageArea.append(image);
    }
    paint();
  }

  function showFrame() {
    frameReady = false;
    frameSelect.value = frameIndex;
    previous.disabled = frameIndex === 0;
    next.disabled = frameIndex === result.samples.length - 1;
    proposalIndex = 0;
    imageArea.replaceChildren();
    const index = frameIndex;
    const image = new Image();
    frameImage = image;
    image.className = "segmentation-frame";
    image.alt = "Sampled video frame at " + analysisTime(result.samples[index].timestamp_s);
    image.onload = () => { if (frameImage === image) { frameReady = true; paint(); } };
    image.onerror = () => {
      if (frameImage !== image) return;
      message.textContent = "Could not load this sampled frame.";
      message.classList.add("error");
      paint();
    };
    image.src = "/api/analyses/" + run.id + "/samples/" + index + "/frame";
    imageArea.append(image);
    showMask();
  }

  async function saveDecision(decision) {
    const proposal = selection();
    if (!proposal || saving || !maskReady || !frameReady) return;
    saving = true;
    message.textContent = "Saving…";
    paint();
    try {
      const saved = await analysisRequest("/api/analyses/" + run.id + "/reviews/" + proposal.proposal_id, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      });
      if (!panel.isConnected) return;
      reviews.set(saved.proposal_id, saved);
      message.textContent = "Decision saved. You can change it at any time.";
      message.classList.remove("error");
    } catch (error) {
      message.textContent = error.message;
      message.classList.add("error");
    } finally { saving = false; paint(); }
  }

  panel.refreshDecisions = async () => {
    try {
      const saved = await analysisRequest("/api/analyses/" + run.id + "/reviews");
      if (!panel.isConnected) return;
      reviews = new Map(saved.map(review => [review.proposal_id, review]));
      paint();
    } catch (error) { message.textContent = error.message; }
  };
  frameSelect.addEventListener("change", () => { frameIndex = Number(frameSelect.value); showFrame(); });
  previous.addEventListener("click", () => { if (frameIndex > 0) { frameIndex--; showFrame(); } });
  next.addEventListener("click", () => { if (frameIndex + 1 < result.samples.length) { frameIndex++; showFrame(); } });
  showFrame();
  panel.refreshDecisions();
  return panel;
};
