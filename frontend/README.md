# frontend

实验室预约系统的 Vue 3 + Vite 前端（Element Plus）。开发时通过代理访问后端的 `/api` 与 `/uploads`。

## 环境

- Node.js：`^22.18.0` 或 `>=24.12.0`（见 `package.json` → `engines`）
- 后端默认：`http://127.0.0.1:8000`（见 `.env.development`）

```text
VITE_API_BASE_URL=http://127.0.0.1:8000
```

## 常用命令

在本目录下：

```sh
npm install
npm run dev      # http://127.0.0.1:5173
npm run build
npm run preview
npm test
```

完整的本机启动、数据库与排障说明见仓库根目录的 [部署与运行手册](../部署与运行手册.md)。
