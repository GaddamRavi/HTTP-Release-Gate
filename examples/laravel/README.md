# Check a Laravel API before deployment

This example adds two read-only routes to a fresh Laravel application and checks them with HTTP Release Gate: one route returns a products array and passes, and one route returns `503` and is blocked. No database or extra framework files are needed.

## Prerequisites

- Laravel 11 or 12 (example environment)
- PHP 8.2 or newer
- Python 3.10 or newer, with HTTP Release Gate installed:

```bash
pipx install http-release-gate
```

## 1. Add the routes

In a fresh Laravel 11/12 application, run `php artisan install:api` first if `routes/api.php` does not exist yet. Then add these routes to `routes/api.php`:

```php
<?php

use Illuminate\Http\JsonResponse;
use Illuminate\Support\Facades\Route;

Route::get('/products', function (): JsonResponse {
    return response()->json([
        ['id' => 1, 'name' => 'Example product', 'price' => 10],
        ['id' => 2, 'name' => 'Another product', 'price' => 20],
    ]);
});

Route::get('/health', function (): JsonResponse {
    return response()->json(['status' => 'unavailable'], 503);
});
```

`GET /api/products` returns a JSON array with HTTP `200`. `GET /api/health` returns a JSON object with HTTP `503`, simulating an unavailable service.

## 2. Start Laravel on 127.0.0.1

From the Laravel application directory, start Artisan bound to the loopback address (HTTP Release Gate only targets `127.0.0.1`):

```bash
php artisan serve --host=127.0.0.1 --port=8000
```

Leave this terminal running.

## 3. Run the two checks

In a second terminal, check the products route:

```bash
http-release-gate --port 8000 --route /api/products
```

Expected result: the check passes and the command exits with code `0` (all limits passed), because `/api/products` returns HTTP `200` with a JSON array.

Then check the unavailable route:

```bash
http-release-gate --port 8000 --route /api/health
```

Expected result: the check blocks and the command exits with code `1` (a check blocked the build), because `/api/health` returns HTTP `503` instead of a successful response.

Exit code `2` would mean invalid configuration or a report write failure, rather than a passing or blocked check.

## 4. Clean up

Press `Ctrl+C` in the Artisan terminal to stop the server. Remove the two example routes from `routes/api.php` if you only added them for this check.
