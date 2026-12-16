# Problem & Users — Table Reservation Agent

> Documentation for the **Table Reservation Agent** built in the **Ziro.digital 20-Day Agent Internship**.
> This document defines the target users, current operational pain points, user stories, and planned project scope and approval rules.

---

## 1. Who Uses the Agent?

The Table Reservation Agent is designed for two primary user groups who interact around restaurant and café table bookings:

### A. Dining Guest (Customer)
- Wants to book a restaurant table quickly and conveniently through WhatsApp.
- Needs to check available dates, times, and table capacity before committing to a visit.
- May need to modify the date, time, or party size—or cancel an existing reservation—when plans change.
- Wants instant booking confirmations and timely reminders so they know their table is secured.
- Prefers a fast, conversational experience rather than waiting on unanswered phone calls or back-and-forth manual messages.

### B. Restaurant Manager
- Handles multiple incoming customer reservations simultaneously, especially during peak lunch, dinner, and weekend hours.
- Needs to check real-time table availability accurately and prevent double bookings.
- Wants to create, update, and cancel reservations efficiently without interrupting floor service.
- Needs clear visibility into upcoming bookings, party sizes, and customer contact details.
- Must review and approve sensitive or high-impact reservation requests before they are confirmed.

---

## 2. Their Pain Points Today

Many restaurants and cafés still manage table reservations manually through phone calls, ad-hoc WhatsApp chats, and pen-and-paper notebooks. This manual workflow creates recurring problems for both customers and restaurant operations:

- **Missed customer calls during busy hours:** Staff serving guests during peak lunch and dinner rushes often cannot answer the phone, causing frustrated diners to book elsewhere.
- **Double-booked tables:** Writing reservations across paper notebooks and separate chat threads leads to overlapping bookings for the same table and time slot.
- **Difficulty checking table availability quickly:** Managers have to flip through pages or scroll through old messages to see which tables are free, slowing down every inquiry.
- **Lost, incomplete, or incorrect reservation details:** Handwritten notes or rushed messages frequently miss key details such as party size, contact number, or special requests.
- **Time wasted on booking changes and cancellations:** Manually finding an existing entry to reschedule or cancel takes staff away from guests already in the restaurant.
- **Weekend and holiday no-shows:** Without structured confirmations and reminders, customers forget bookings or fail to notify the restaurant when plans change, leaving tables empty during peak hours.
- **Difficulty communicating confirmations and reminders:** Sending manual confirmation texts and follow-up reminders to every guest is time-consuming and easy to skip when the floor is busy.
- **Struggling with large-group and special requests:** Coordinating big parties, private dining areas, or deposit requirements over scattered messages increases the risk of miscommunication or unauthorized commitments.

### Impact on Customers and Operations
- **For customers:** Slow replies, uncertainty about whether a table is actually held, and unpleasant surprises on arrival when a booking is missing or double-booked.
- **For restaurant operations:** Lost revenue from missed calls and no-shows, wasted staff time, lower table turnover efficiency, and unnecessary stress during peak service hours.

---

## 3. Five User Stories

1. **Book a table:**
   As a dining guest, I want to reserve a table for a specific date, time, and party size through WhatsApp, so that I can confirm my visit quickly without waiting for a phone call.

2. **Check availability:**
   As a dining guest, I want to check which tables and time slots are available for my preferred date and party size, so that I can choose a suitable time before making a booking.

3. **Modify a reservation:**
   As a dining guest, I want to change the date, time, or party size of my existing reservation over WhatsApp, so that my booking stays accurate when my plans change.

4. **Cancel a reservation:**
   As a dining guest, I want to cancel my existing reservation easily, so that I can free up the table for other guests and avoid leaving the restaurant with an unexpected no-show.

5. **Large-group approval:**
   As a restaurant manager, I want to review and approve reservation requests for parties above 10 guests before they are confirmed, so that I can verify seating capacity and floor arrangements beforehand.

---

## 4. Project Scope and Reservation Approval Rules

### Intended Agent Scope
The Table Reservation Agent is planned to support the following core capabilities:
- **WhatsApp-based reservation conversations:** Natural, conversational handling of guest reservation inquiries on WhatsApp.
- **Table availability checking:** Looking up open tables and time slots based on date, time, and party size.
- **Creating, updating, and cancelling reservations:** Managing the full reservation lifecycle in structured records to prevent double bookings.
- **Reservation confirmations and reminders:** Sending clear booking confirmations and timely reminders to help reduce no-shows.
- **Human-in-the-loop approval:** Pausing sensitive actions so a restaurant manager can review and explicitly approve or reject them.

### Mandatory Manager Approval Conditions
To protect restaurant operations, seating capacity, and financial policies, the agent **must not** independently finalize any of the following actions without explicit manager approval:
1. **Reservations for groups above 10 guests**
2. **Reservations requesting a private dining area**
3. **Any request involving a deposit**

Whenever a conversation triggers any of these conditions, the agent must pause execution and request manager approval before confirming or proceeding.
