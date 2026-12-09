import { http, HttpResponse } from 'msw';
import { setupServer } from 'msw/node';
import { volume } from './fixtures';

// Defaults every test gets; tests override them with server.use().
export const server = setupServer(
  http.get('/api/downloads/volume', () => HttpResponse.json(volume)),
  http.get('/api/local-fetch/scripts', () => HttpResponse.json([])),
  http.get('/api/library/tags', () => HttpResponse.json([])),
  http.get('/api/shared/tags', () => HttpResponse.json([])),
  http.get('/api/tags', () => HttpResponse.json([])),
);
