# Mock Service Hub API Reference

Base URL: https://api.mock-service-hub.test/v1
Auth: Bearer token

## Leads

### `GET /leads`
**Auth:** Bearer · **Rate limit:** 100/min
> **Description:** Returns a paginated list of leads with basic profile fields.

**Response:** `{ data: [{ id, name, email, phone, status, ownerId, createdAt }], total, page }`

**Errors:** 401 unauthorized, 403 forbidden

**Data touched:** leads, owners.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `page` | number | no | Page number, 1-based |
| `pageSize` | number | no | Items per page |
| `status` | string | no | Filter by lead status |

### `GET /leads/{id}`
**Auth:** Bearer · **Rate limit:** 100/min
> **Description:** Returns a single lead by id, including profile and status.

**Response:** `{ id, name, email, phone, status, ownerId, source, createdAt, updatedAt }`

**Errors:** 401 unauthorized, 404 not found

**Data touched:** leads.

## Calls

### `GET /calls`
**Auth:** Bearer · **Rate limit:** 60/min
> **Description:** Returns call activity records, filterable by lead and date range.

**Response:** `{ data: [{ id, leadId, direction, durationSeconds, outcome, startedAt }], total }`

**Errors:** 401 unauthorized

**Data touched:** calls, leads.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `leadId` | string | no | Filter calls for a specific lead |
| `from` | string | no | ISO start date of the range |
| `to` | string | no | ISO end date of the range |

## Emails

### `GET /emails`
**Auth:** Bearer · **Rate limit:** 60/min
> **Description:** Returns email activity records, filterable by lead and date range.

**Response:** `{ data: [{ id, leadId, subject, status, openedAt, sentAt }], total }`

**Errors:** 401 unauthorized

**Data touched:** emails, leads.

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `leadId` | string | no | Filter emails for a specific lead |
| `from` | string | no | ISO start date of the range |
| `to` | string | no | ISO end date of the range |
