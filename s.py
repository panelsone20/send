import smtplib
import dns.resolver
import dns.exception
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
import logging
from collections import defaultdict
import threading

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# Cache for MX records to avoid repeated DNS lookups
mx_cache = {}
cache_lock = threading.Lock()

# Track failed domains to skip them quickly
failed_domains = {}
failed_domains_lock = threading.Lock()

# Function to get MX records for a domain with timeout and caching
def get_mx_records(domain, timeout=5):
    # Check cache first
    with cache_lock:
        if domain in mx_cache:
            cache_time, records = mx_cache[domain]
            if time.time() - cache_time < 3600:  # Cache for 1 hour
                return records
    
    # Check if domain has been failing repeatedly
    with failed_domains_lock:
        if domain in failed_domains and failed_domains[domain] > 3:
            logging.debug(f"Domain {domain} has failed too many times, skipping")
            return []
    
    try:
        resolver = dns.resolver.Resolver()
        resolver.timeout = timeout
        resolver.lifetime = timeout
        
        records = resolver.resolve(domain, 'MX')
        mx_records = sorted(records, key=lambda record: record.preference)
        result = [str(record.exchange) for record in mx_records]
        
        # Store in cache
        with cache_lock:
            mx_cache[domain] = (time.time(), result)
        
        return result
        
    except dns.exception.Timeout:
        logging.warning(f"DNS timeout for domain: {domain}")
        with failed_domains_lock:
            failed_domains[domain] = failed_domains.get(domain, 0) + 1
        return []
    except dns.resolver.NoAnswer:
        logging.warning(f"No MX records found for domain: {domain}")
        with failed_domains_lock:
            failed_domains[domain] = failed_domains.get(domain, 0) + 1
        return []
    except dns.resolver.NXDOMAIN:
        logging.warning(f"Domain does not exist: {domain}")
        with failed_domains_lock:
            failed_domains[domain] = failed_domains.get(domain, 0) + 1
        return []
    except Exception as e:
        logging.warning(f"DNS error for domain {domain}: {e}")
        with failed_domains_lock:
            failed_domains[domain] = failed_domains.get(domain, 0) + 1
        return []

# Function to send a single email via MX record
def send_single_email(to_email, from_email, from_name, subject, html_body):
    try:
        domain = to_email.split('@')[1]
        
        # Quick check for obviously invalid emails
        if len(domain) < 4 or '.' not in domain:
            logging.warning(f"Invalid domain in email: {to_email}")
            return False
        
        mx_records = get_mx_records(domain)
        
        if not mx_records:
            logging.debug(f"No MX records for {domain}, skipping {to_email}")
            return False

        # Create message
        msg = MIMEMultipart()
        msg['Subject'] = subject
        msg['From'] = f"{from_name} <{from_email}>"
        msg['To'] = to_email
        msg.attach(MIMEText(html_body, 'html'))

        # Try each MX record with timeout (max 3 attempts)
        for mx in mx_records[:3]:
            try:
                # Use shorter timeout for SMTP connection
                with smtplib.SMTP(mx, timeout=8) as server:
                    server.sendmail(from_email, [to_email], msg.as_string())
                    logging.info(f"Email sent to {to_email} via {mx}")
                    
                    # Success - reset failed count for this domain
                    with failed_domains_lock:
                        if domain in failed_domains:
                            failed_domains[domain] = max(0, failed_domains[domain] - 1)
                    
                    return True
                    
            except smtplib.SMTPServerDisconnected:
                logging.debug(f"Server disconnected for {to_email} via {mx}")
                continue
            except smtplib.SMTPConnectError:
                logging.debug(f"Connection error for {to_email} via {mx}")
                continue
            except smtplib.SMTPRecipientsRefused:
                logging.warning(f"Recipient refused for {to_email} - invalid email?")
                return False  # Don't retry with other MX if recipient is invalid
            except Exception as e:
                logging.debug(f"Failed to send to {to_email} via {mx}: {str(e)[:50]}")
                continue
        
        # If we get here, all MX records failed
        with failed_domains_lock:
            failed_domains[domain] = failed_domains.get(domain, 0) + 1
        
        logging.debug(f"All MX records failed for {to_email}")
        return False
        
    except Exception as e:
        logging.error(f"Error sending to {to_email}: {str(e)[:100]}")
        return False

# Function to send batch of emails (each to different domains)
def send_batch_emails(batch_emails, from_email, from_name, subject, html_body):
    successful = 0
    failed = 0
    
    # Process each email in the batch concurrently
    # Use inner ThreadPoolExecutor for maximum parallelism
    with ThreadPoolExecutor(max_workers=30) as inner_executor:
        future_to_email = {
            inner_executor.submit(send_single_email, email, from_email, from_name, subject, html_body): email 
            for email in batch_emails
        }
        
        for future in as_completed(future_to_email):
            email = future_to_email[future]
            try:
                # Short timeout for each email operation
                if future.result(timeout=20):
                    successful += 1
                else:
                    failed += 1
            except Exception as e:
                logging.error(f"Exception for {email}: {str(e)[:50]}")
                failed += 1
    
    return successful, failed

# Function to read email list from a file
def read_email_list(file_path):
    try:
        with open(file_path, 'r') as file:
            emails = [line.strip() for line in file if line.strip()]
        logging.info(f"Loaded {len(emails)} emails from {file_path}")
        return emails
    except FileNotFoundError:
        logging.error(f"File not found: {file_path}")
        return []
    except Exception as e:
        logging.error(f"Error reading file {file_path}: {e}")
        return []

# Function to batch the email list
def batch_email_list(email_list, batch_size):
    for i in range(0, len(email_list), batch_size):
        yield email_list[i:i + batch_size]

# Function to read HTML content from a file
def read_html_file(file_path):
    try:
        with open(file_path, 'r', encoding='utf-8') as file:
            content = file.read()
        logging.info(f"Loaded HTML content from {file_path}")
        return content
    except FileNotFoundError:
        logging.error(f"HTML file not found: {file_path}")
        return "<html><body>Test email</body></html>"
    except Exception as e:
        logging.error(f"Error reading HTML file: {e}")
        return "<html><body>Test email</body></html>"

def main():
    # Email details
    from_email = "noreply@blacknightpay.com"
    from_name = "BlackNight Billing"
    subject = "[URGENT]: $domain - Payment declined, suspension in 24h"

    # Read HTML content from file
    html_body = read_html_file('offer.html')
    
    # Read email list from file
    email_list = read_email_list('all.txt')
    
    if not email_list:
        logging.error("No emails to send")
        return
    
    total_emails = len(email_list)
    logging.info(f"Total emails to send: {total_emails}")

    # Send email in batches - adjust batch size based on your needs
    batch_size = 100  # Number of emails per batch
    batches = list(batch_email_list(email_list, batch_size))
    
    total_sent = 0
    total_failed = 0
    batch_number = 0
    start_time = time.time()

    # Use ThreadPoolExecutor for batches
    with ThreadPoolExecutor(max_workers=10) as executor:
        futures = []
        
        for batch in batches:
            batch_number += 1
            logging.info(f"Submitting batch {batch_number}/{len(batches)} with {len(batch)} emails")
            
            # Submit batch for processing
            future = executor.submit(send_batch_emails, batch, from_email, from_name, subject, html_body)
            futures.append((future, batch_number, len(batch)))
            
            # Very small delay between submitting batches to prevent overwhelming
            time.sleep(0.5)

        # Process results as they complete
        for future, batch_num, batch_size in futures:
            try:
                successful, failed = future.result(timeout=60)
                total_sent += successful
                total_failed += failed
                
                # Calculate running stats
                elapsed = time.time() - start_time
                rate = total_sent / elapsed if elapsed > 0 else 0
                
                logging.info(f"Batch {batch_num}: {successful} sent, {failed} failed")
                logging.info(f"Progress: {total_sent}/{total_emails} sent, Rate: {rate:.1f} emails/sec")
                
            except Exception as exc:
                logging.error(f"Batch {batch_num} failed: {exc}")
                total_failed += batch_size

    # Final statistics
    elapsed_time = time.time() - start_time
    logging.info("=" * 50)
    logging.info(f"FINAL RESULTS:")
    logging.info(f"Total sent: {total_sent}")
    logging.info(f"Total failed: {total_failed}")
    logging.info(f"Success rate: {(total_sent/total_emails)*100:.1f}%")
    logging.info(f"Total time: {elapsed_time:.1f} seconds")
    logging.info(f"Average speed: {total_sent/elapsed_time:.1f} emails/second")
    
    # Show cache stats
    logging.info(f"MX Records cached: {len(mx_cache)} domains")
    logging.info(f"Failed domains tracked: {len(failed_domains)}")

if __name__ == "__main__":
    main()