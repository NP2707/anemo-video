# Anemo Video

An interactive underwater-video review prototype for the Anemo Robotics take-home.

## Focus

I chose identification and classification because I found the combination of
visual evidence, biological knowledge and uncertainty the most interesting part
of the problem. The starting point is helping a biologist inspect candidate
animals and retain decisions that can become useful labelled data.

## How it works and where it fails

Upload a video, sample eight frames or choose a rate up to 10 fps within the scan
250-frame limit, inspect the segmentation overlays, and accept or reject individual
proposals. FastAPI serves
the app, PostgreSQL saves results and review decisions, and a local NVIDIA GPU
runs one analysis at a time.

I explicitly prompt [SAM 3](https://github.com/facebookresearch/sam3) with
**“fish”** and **“octopus.”** Its pretrained language–vision associations guide
which regions it detects and segments; it was not trained on these clips.
Sampling can miss brief appearances, and poor visibility or background objects
can cause mistakes. Frames are analysed independently, so detections are not
unique-animal counts or species identifications.

Local experiments compared SAM 2, Grounding DINO, SigLIP2 and SAM 3. The
experimental classification panel uses [Qwen3-VL-4B](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct)
on fish crops and checks proposed names against [FishBase](https://www.fishbase.se/).
It produces tentative alternatives, sometimes with incorrect features or names;
a valid database name does not verify the fish's
identity. The panel is collapsed until opened and runs only on click; suggestions
and contradictory observations remain visibly experimental.
Denmark is an assumed location, filenames supply habitat clues, and depth is
unknown. No calibrated species probabilities are claimed.

## AI assistance and verification

I chose the system architecture and directed the implementation. All code was
written by AI and verified by me. Reviewing the initial counts led me to request
visible masks and saved accept/reject decisions so predictions could be checked.
Automated tests and browser checks covered uploads, playback, mask alignment and
persistence; local model runs checked runtime and qualitative behaviour.

## With another week

Time limited the app to a small part of SAM's capabilities. I would add video
tracking, mask propagation and interactive prompt/mask refinement for smoother
segmentation and following animals through a clip. I would also automate
candidate-moment selection and collect verified species labels for evaluation
and later training. Bayesian inference could combine species priors with observed
traits and context; a Bayesian network could represent dependencies
between evidence sources. Reliable likelihoods and calibration remain to be
established. I also explored a chat agent using SAM and a species corpus as
tools; the implemented direction uses a fixed pipeline to keep the scope small.

[Local setup and checks](docs/development.md) ·
[Inference setup](inference/README.md) ·
[Review-server deployment](docs/home-server.md)
