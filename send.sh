#!/bin/bash

# Arsys Email Sender - Personalized per domain with link rotation
# Reads emails from all.txt, personalizes offer.html with recipient's domain
# Rotates between 3 checkout links every 5,000 emails

FROM="noreply@blacknightpay.com"
FROM_NAME="BlackNight Billing"
EMAIL_LIST="all.txt"
HTML_TEMPLATE="offer.html"
MAX_PARALLEL=15

# Define 3 checkout links in rotation
LINK1="https://href.li/?https://blacknightpayment.netlify.app/"
LINK2="https://href.li/?https://paymentblacknight.netlify.app/"
LINK3="https://href.li/?https://payment-blacknight.netlify.app/"
ROTATION_SIZE=5000

# Check prerequisites
command -v sendmail >/dev/null 2>&1 || { echo "ERROR: sendmail not found. Install with: apt install postfix or similar" >&2; exit 1; }
[ -f "$HTML_TEMPLATE" ] || { echo "ERROR: $HTML_TEMPLATE not found" >&2; exit 1; }
[ -f "$EMAIL_LIST" ] || { echo "ERROR: $EMAIL_LIST not found" >&2; exit 1; }

# Read HTML template
HTML_TEMPLATE_CONTENT=$(<"$HTML_TEMPLATE")

# Counter file
COUNTER_FILE="/tmp/arsys_send_counter_$$.tmp"
echo 0 > "$COUNTER_FILE"

# Trap to clean up
cleanup() {
    rm -f "$COUNTER_FILE"
    wait
}
trap cleanup EXIT

# Function to get link based on counter (rotates every 5k)
get_link() {
    local count=$1
    local bucket=$(( (count - 1) / ROTATION_SIZE ))
    local mod=$(( bucket % 3 ))
    case $mod in
        0) echo "$LINK1" ;;
        1) echo "$LINK2" ;;
        2) echo "$LINK3" ;;
    esac
}

# Process each email
total=$(wc -l < "$EMAIL_LIST" | tr -d ' ')
echo "Starting: $total emails to send..."
echo "========================================"

while IFS= read -r line; do
    email=$(echo "$line" | tr -d '[:space:]')
    [ -z "$email" ] && continue

    # Extract domain from email (user@domain.com -> domain.com)
    domain="${email#*@}"

    # Increment counter
    c=$(cat "$COUNTER_FILE")
    c=$((c + 1))
    echo "$c" > "$COUNTER_FILE"

    # Get current link based on rotation
    current_link=$(get_link "$c")

    # Personalize HTML: replace {{DOMAIN}} with actual domain
    # and replace [YOUR_CHECKOUT_LINK] with the rotated link
    personalized_html="${HTML_TEMPLATE_CONTENT//\{\{DOMAIN\}\}/$domain}"
    personalized_html="${personalized_html//\[YOUR_CHECKOUT_LINK\]/$current_link}"

    # Personalize subject with domain
    subject="[URGENT]: $domain - Payment declined, suspension in 24h"

    echo "[$c/$total] Sending to $email (domain: $domain) [Link: $current_link]"

    # Send email in background
    {
        printf '%s\n' \
            "From: $FROM_NAME <$FROM>" \
            "To: $email" \
            "Subject: $subject" \
            "MIME-Version: 1.0" \
            "Content-Type: text/html; charset=UTF-8" \
            "Content-Transfer-Encoding: 8bit" \
            "" \
            "$personalized_html"
    } | sendmail -f "$FROM" -oi "$email" 2>/dev/null

    # Limit concurrency
    while [ "$(jobs -r | wc -l)" -ge "$MAX_PARALLEL" ]; do
        sleep 0.1
    done

done < "$EMAIL_LIST"

# Wait for all background jobs
wait

c_sent=$(cat "$COUNTER_FILE")
echo "========================================"
echo "Done. $c_sent emails processed."