module.exports = {
  apps: [
    {
      name: 'mirofish-backend',
      cwd: './backend',
      interpreter: 'none',
      script: 'uv',
      args: 'run python run.py',
      env: {
        FLASK_ENV: 'production',
      },
    },
    {
      name: 'mirofish-frontend',
      cwd: './frontend',
      script: 'npx',
      args: 'vite --host 0.0.0.0 --port 7860',
      env: {
        NODE_ENV: 'production',
      },
    },
  ],
};
