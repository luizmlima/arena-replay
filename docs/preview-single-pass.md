# Single-pass preview

The API generates previews directly from a selected piece when the validated range is entirely inside one recording segment. Trim, timestamps, FPS, scaling and the existing burned-in watermark are applied together. A temporary file is probed before publication; unexpected duration, codec or resolution fails closed. Original files and purchase export logic are unchanged. Cross-segment selections retain the previous two-stage path. Existing capacity, rate, expiry and private-file checks are unchanged.

Set `ARENA_PREVIEW_SINGLE_PASS=0` before starting the API to restore the previous path for every preview. Default `1` enables the optimization for one-piece selections. The VAAPI encoder settings and operation-level fallback semantics remain unchanged. Hybrid export is unchanged and must remain experimental.

Validate on the Dell with strict VAAPI, then concurrent API calls, and visually check both paths on phones and real camera footage before pilot approval. The diagnostic single-pass timing is not an API latency guarantee.
