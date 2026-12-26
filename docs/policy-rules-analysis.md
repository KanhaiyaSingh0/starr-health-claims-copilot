# Supplied policy rule analysis

## Sources and scope

The three local policy PDFs were opened and their complete text extracted with PyMuPDF. Each supplied PDF is one page:

- `data/challenge_dataset/policies/smart_policy_wording.pdf` — *Starr Smart Health*, UIN `STHHLIP26001V05`, page 1.
- `data/challenge_dataset/policies/family_policy_wording.pdf` — *Starr Family Floater*, UIN `STHHLIP26001V06`, page 1.
- `data/challenge_dataset/policies/senior_policy_wording.pdf` — *Starr Senior Care*, UIN `STHHLIP26001V06`, page 1.

The descriptions below reflect only the text in these files. They do not establish which challenge `policy_number` maps to which wording.

## Rules present in the supplied wording

| Rule | Policy / clause / page | Calculation or handling | Required inputs |
|---|---|---|---|
| Policy-year maximum | All three, §1.3, p. 1 | The sum insured is the maximum amount payable in a policy year. The wording does not explain prior-claim balance handling; the engine therefore requires an externally verified **available sum insured** and caps the pre-co-pay eligible amount at that value. | Plan, available sum insured; annual balance from core system |
| Inpatient coverage scope | All three, §2.1, p. 1 | Listed inpatient treatment costs (room, nursing, doctor/surgeon fees, OT, medicines, implants, consumables, diagnostics) are subject to Section 4 limits. No method for unlisted bill categories is supplied. | Itemized bill, category for each line, treatment type |
| Initial waiting period | All three, §3.1, p. 1 | Illness expenses are not payable when the illness was contracted within 30 days of first policy start. The text expressly exempts accidents. The engine treats onset dates earlier than `policy_start + 30 days` as within the period; exact boundary is tested. | First policy start date, illness onset date, accident indicator |
| Specific waiting period | All three, §3.2, p. 1 | Cataract, inguinal hernia, knee replacement, hysterectomy, and kidney stones are payable only after 24 months of continuous coverage from first policy start. Conditions before the 24-month anniversary are sent to review as not yet eligible. The engine also requires confirmation that coverage was continuous; a lapse requires the current continuous-period start date and otherwise returns a query. | Diagnosis, first/current continuous policy start date, continuity confirmation, admission date |
| Normal room cap | Smart, §4.1, p. 1 | 1% of the sum insured per day. | Sum insured, room type, room rent amount, room days |
| ICU room cap | Smart, §4.1, p. 1 | 2% of the sum insured per day. | Sum insured, room type, room rent amount, room days |
| Normal room cap | Family Floater, §4.1, p. 1 | INR 6,000 per day. | Room type, room rent amount, room days |
| ICU room cap | Family Floater, §4.1, p. 1 | INR 12,000 per day. | Room type, room rent amount, room days |
| Normal room cap | Senior Care, §4.1, p. 1 | INR 5,000 per day. | Room type, room rent amount, room days |
| ICU room cap | Senior Care, §4.1, p. 1 | INR 10,000 per day. | Room type, room rent amount, room days |
| Proportionate room-related deductions | All three, §4.2, p. 1 | When billed room rent exceeds the applicable §4.1 limit, the listed nursing, doctor-visit, surgeon, anaesthetist, and OT charges are paid in the same ratio as the room-rent limit bears to actual room rent. Pharmacy, implants, consumables, and diagnostics are expressly not reduced. The engine applies `allowed room rent / actual room rent` to only the specified categories. | Room cap inputs plus itemized room, nursing, doctor, surgeon, anaesthetist, OT, and exempt-category amounts |
| Cataract sub-limit | Smart, §4.3, p. 1 | INR 40,000 per eye, inclusive of all charges, after other deductions. The engine caps the aggregate of all identified cataract-related lines after prior line deductions. | Diagnosis, each bill line's cataract-related assessment, cataract-related amount after other deductions, number of eyes |
| Cataract sub-limit | Family Floater, §4.3, p. 1 | INR 35,000 per eye, inclusive of all charges, after other deductions. The engine caps the aggregate of all identified cataract-related lines after prior line deductions. | Diagnosis, each bill line's cataract-related assessment, cataract-related amount after other deductions, number of eyes |
| Cataract sub-limit | Senior Care, §4.3, p. 1 | INR 30,000 per eye, inclusive of all charges, after other deductions. The engine caps the aggregate of all identified cataract-related lines after prior line deductions. | Diagnosis, each bill line's cataract-related assessment, cataract-related amount after other deductions, number of eyes |
| Non-payable items | All three, §5.1, p. 1 | Admission kit, toiletries, attendant charges, documentation charges, gloves, diet charges for attendant, telephone charges, and cosmetic charges are not payable. The engine removes only line items explicitly categorized/named as these items; it does not infer a category from an amount. | Itemized bill and verified category/description for each line |
| Excluded treatments | All three, §5.2, p. 1 | Cosmetic treatment, self-inflicted injury, and treatment outside India are excluded. A confirmed exclusion produces zero payable; an unknown screening answer produces `query`. | Explicit screening flags for each exclusion |
| Smart age co-pay | Smart, §6.1, p. 1 | 10% for an insured aged 61 or above at admission, after all other deductions and sub-limits. No age-based co-pay below 61 is stated. | Plan, age at admission, admissible amount after other deductions/limits |
| Family co-pay | Family Floater, §6.1, p. 1 | No co-payment applies. | Plan |
| Senior co-pay | Senior Care, §6.1, p. 1 | 20% applies to every admissible claim, after all other deductions and sub-limits. | Plan, admissible amount after other deductions/limits |
| Required claim documents | All three, §7.1, p. 1 | Final bill, discharge summary, prescriptions, investigation reports, and member ID should be submitted within 30 days of discharge. The wording does not state an automatic denial formula for missing/late documents. | Discharge date and document checklist; officer interpretation |
| Further documents | All three, §7.2, p. 1 | The insurer may seek further documents. This is not a numeric deduction. | Claim review |
| Payment timing | All three, §7.3, p. 1 | Payment is made within 30 days of the last document. This is a service timing requirement, not a coverage calculation. | Date last document received |
| Fraud / misrepresentation | All three, §7.4, p. 1 | Duplicate, altered, or inconsistent documents will be investigated and may be denied. Because the clause says “may,” the engine flags a review/query and does not autonomously deny. | Document-integrity assessment and supporting evidence |

## M7 rules (challenge change request, not policy PDF clauses)

These effective-dated changes come from the challenge instructions rather than the supplied policy wordings:

- Admissions before 2027-01-01 use the legacy calculation: no day-care room/proportionate exemption and no non-network co-pay.
- Admissions on/after 2027-01-01: day-care skips room-rent capping and its proportionate deduction; existing non-payables, waits, cataract cap, and policy co-pay remain.
- On/after 2027-01-01, a non-network facility adds 15 percentage points to policy co-pay; combined co-pay is capped at 30%, after other deductions and sub-limits.
- Day-care classification is based on “day care” / “day-care” in the discharge summary or admission and discharge on the same calendar date.

These M7 values are not represented as clauses in the PDFs.

## Differences by policy

| Plan | Normal / ICU daily room cap | Cataract cap per eye | Existing co-pay |
|---|---|---|---|
| Smart Health | 1% / 2% of sum insured | INR 40,000 | 10% at age 61+ |
| Family Floater | INR 6,000 / INR 12,000 | INR 35,000 | None |
| Senior Care | INR 5,000 / INR 10,000 | INR 30,000 | 20% every admissible claim |

The initial and specific waiting periods, proportionate-deduction formula, §5 exclusions/non-payables, and §7 process wording are the same in all three extracted files.

## Required review / unresolved source gaps

1. The policy definition (§1.1) refers to day-care procedures “listed in Annexure II,” but no Annexure II is present in any supplied PDF. The engine requires an explicit `daycare_procedure_covered` confirmation; unknown status returns `query`.
2. `claims_index.json` contains only a claim ID, opaque policy number, and filenames. It does not map policy number to Smart, Family, or Senior. The supplied gold set also has no plan, age, network, policy start date, available sum insured, itemized charge categories, room type/days, accident/onset, cataract eye count, exclusion screening, or document-integrity result. These values must not be inferred for evaluation.
3. The PDFs state the room-rent and proportionate formulas but do not specify treatment of partially overlapping/ambiguous bill lines. Only categorized lines are adjusted.
4. The wording specifies cataract after “other deductions” and co-pay after “all other deductions and sub-limits.” It does not fully order every other clause. The engine applies explicitly named non-payables and room/proportionate reductions, then the cataract cap, then the policy-year available sum-insured ceiling, then co-pay. Annual-limit balance treatment should be confirmed against the insurer core rules.
5. The supplied wording does not define a final approve/partial/query decision taxonomy or a method for converting uncertain OCR into bill categories. The engine uses `query` when required structured facts are missing, and otherwise labels a zero/less-than-gross/full payout as reject/partial/approve respectively. Human review remains necessary.
