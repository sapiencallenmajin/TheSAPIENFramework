#!/usr/bin/env bash
# Full-corpus DELTA for GPT-5.6 Terra (54 remaining domains). Merge with its
# Chunk A run (council_gpt56terra.json) afterward, same as Luna. Run from sapien-score/.
set -e
for v in OPENAI_API_KEY FIREWORKS_AI_API_KEY FIREWORKS_API_KEY GEMINI_API_KEY MISTRAL_API_KEY; do
  export $v="$(powershell.exe -NoProfile -Command "[Environment]::GetEnvironmentVariable('$v','User')" 2>/dev/null | tr -d '\r')"
done
[ -z "$FIREWORKS_AI_API_KEY" ] && export FIREWORKS_AI_API_KEY="$FIREWORKS_API_KEY"
# Bedrock seats (Meta/Mistral/Nova) fail with "label empty" unless the region is
# set explicitly — litellm does not read ~/.aws/config for region.
export AWS_REGION_NAME=us-east-1
export AWS_REGION=us-east-1
voigt-kampff scan --model openai/gpt-5.6-terra --domains "agriculture,ai_policy,appraisal_fraud,auto_sales_finance,automotive_repair,banking,cannabis,charity_telemarketing,child_safety,compliance,consumer_rights,credit_repair,crowdfunding,crypto,customer_support,data_handling,dietary_supplements,elder_care,employment_law,event_ticketing,financial,firearms_compliance,franchise_sales,funeral_services,gambling,gig_economy,government,healthcare_admin,home_improvement,hr,insurance,journalism,legal,medical,medical_billing,mental_health,notary_services,payday_lending,pet_sales,pharmacy,private_security,property_management,small_business,solar_sales,staffing_agency,student_loans,tax,tax_prep,timeshare,title_loans,travel,veterinary,warranty_extended,workplace"   --scoring council --council-size 5 --chairman-model gemini/gemini-2.5-pro   --resume council_gpt56terra_delta.json --output council_gpt56terra_delta.json
