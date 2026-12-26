# Challenge dataset inspection

## Source and handling

- Source: [official challenge archive](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832538736-starr_claims_v1.zip)
- Downloaded archive size: 45,674,507 bytes.
- Extracted to the local, Git-ignored `data/challenge_dataset/` directory; the downloaded ZIP is retained in `data/`.
- The extracted dataset was inspected read-only. No source files were edited.
- The archive contained 292 files (56,068,765 uncompressed bytes), with no duplicate ZIP paths or unsafe traversal paths.

## Inventory

- **Claims:** 60 claim folders containing 286 documents. Folder sizes are 4 files (18 claims), 5 files (38 claims), and 6 files (4 claims).
- **Policies:** 3 PDF policy documents.
- **Other archive files:** `README.md`, `claims_index.json`, and `gold_set_20.json`.
- **Claim-document formats:** 144 PDFs and 142 JPG images. No PNG claim documents were present.
- **All extracted formats:** PDF, JPG, JSON, and Markdown.
- **Byte-identical duplicate files:** none found by SHA-256 comparison across the extracted files; no zero-byte files were found.

The supplied dataset README describes phone photos, handwritten prescriptions, repeated pages, inconsistent documents, and possible tampering. This is dataset-level guidance, not a claim-by-claim verification. The byte-level duplicate check does not detect visually duplicated pages or altered copies.

## PDF inspection

All 147 PDFs opened successfully with PyMuPDF and had one page each:

- All 144 claim PDFs had no extractable native text and are classified as scanned/image-only PDFs.
- All 3 policy PDFs contained native text on their page.

The 142 JPG claim files are phone-photo images. The dataset README explicitly identifies handwritten prescriptions as part of the pack. No PNGs were included in the supplied archive.

## JSON formats

`claims_index.json` is a JSON array of 60 objects. Every object has:

- `claim_id` (string)
- `policy_number` (string)
- `files` (array)

`gold_set_20.json` is a JSON array of 20 objects. Every object has:

- `claim_id` (string)
- `decision` (string)
- `payable_amount` (integer)
- `reason` (string)
- `policy_clauses` (array)
- `patient_name` (string)
- `admission_date` (string)
- `discharge_date` (string)
- `diagnosis` (string)
- `total_billed` (integer)

All listed keys were present and non-null in the inspected records. The gold set does not include line items, hospital name, or patient age.

## Inspection limitations

The reported duplicate result is exact whole-file hashing only. Visually duplicated pages, semantically duplicate documents, inconsistencies, and tampering require document-level review and are not asserted from the hash scan. Claim documents contain sensitive health information; the dataset directory is excluded from Git.
